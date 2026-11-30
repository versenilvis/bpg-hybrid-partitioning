#!/usr/bin/env bash
set -euo pipefail

src_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
bench_dir="$src_dir/benchbase-tpcc/target/benchbase-postgres"
result_dir="$src_dir/result"
java_bin="${JAVA_HOME:-$HOME/jdks/temurin-23}/bin/java"
pg_bin="${PG_BIN:-/usr/lib/postgresql/16/bin}"
pg_port=55432

# Các thông số của lượt chạy TPC-C
warehouses=2  # Số lượng kho hàng
terminals=4   # Số phiên giả lập chạy giao dịch đồng thời
duration=15   # Thời gian chạy bài đo (giây)
rate=10       # Tốc độ phát sinh giao dịch mục tiêu (giao dịch/giây)

if [[ ! -r "$bench_dir/benchbase.jar" || ! -x "$java_bin" || ! -x "$pg_bin/initdb" ]]; then
    printf 'TPC-C requires the BenchBase PostgreSQL build, Java 23, and PostgreSQL server tools.\n' >&2
    exit 1
fi

mkdir -p -- "$result_dir"
exec 9<"$result_dir"
if ! flock -n 9; then
    printf 'Another TPC-C run is using %s\n' "$result_dir" >&2
    exit 1
fi
find "$result_dir" -mindepth 1 -delete
output_dir="$(mktemp -d "$result_dir/tpcc.XXXXXXXX")"
db_dir="$(mktemp -d /tmp/bpg-tpcc-db.XXXXXXXX)"

cleanup() {
    if [[ -f "$db_dir/data/postmaster.pid" ]]; then
        "$pg_bin/pg_ctl" -D "$db_dir/data" -w -m fast stop > "$output_dir/postgres-stop.log" 2>&1 || return
    fi
    rm -rf -- "$db_dir"
}
trap cleanup EXIT

printf 'Logs and results: %s\n' "$output_dir"
cd -- "$bench_dir"
python3 - "$db_dir" "$pg_port" "$warehouses" "$terminals" "$duration" "$rate" <<'PY'
from pathlib import Path
import secrets
import sys
import xml.etree.ElementTree as ET

db_dir = Path(sys.argv[1])
port, warehouses, terminals, duration, rate = sys.argv[2:]
password = secrets.token_urlsafe(24)
(db_dir / "postgres.password").write_text(password + "\n", encoding="utf-8")
config = ET.parse("config/postgres/sample_tpcc_config.xml")
for key, value in {
    "url": f"jdbc:postgresql://127.0.0.1:{port}/tpcc_smoke?sslmode=disable&reWriteBatchedInserts=true",
    "username": "benchbase",
    "password": password,
    "scalefactor": warehouses,
    "terminals": terminals,
    "works/work/time": duration,
    "works/work/rate": rate,
}.items():
    config.find(key).text = value
config.write(db_dir / "tpcc.xml", encoding="utf-8", xml_declaration=True)
PY

mkdir -- "$db_dir/socket" "$output_dir/results"
"$pg_bin/initdb" -D "$db_dir/data" -U benchbase --auth-local=trust \
    --auth-host=scram-sha-256 --pwfile="$db_dir/postgres.password" > "$output_dir/initdb.log"
"$pg_bin/pg_ctl" -D "$db_dir/data" -l "$output_dir/postgres.log" -w -t 10 \
    -o "-h 127.0.0.1 -p $pg_port -k $db_dir/socket" start

connection=(-h "$db_dir/socket" -p "$pg_port" -U benchbase)
"$pg_bin/createdb" "${connection[@]}" tpcc_smoke
psql=("$pg_bin/psql" -X -v ON_ERROR_STOP=1 "${connection[@]}" -d tpcc_smoke)
benchbase=("$java_bin" -jar benchbase.jar -b tpcc -c "$db_dir/tpcc.xml" -d "$output_dir/results")

"${benchbase[@]}" --create=true --load=true 2>&1 | tee "$output_dir/benchbase.log"
"$pg_bin/pg_dump" --schema-only --no-owner --no-privileges \
    "${connection[@]}" tpcc_smoke > "$output_dir/schema.sql"
"${psql[@]}" -P pager=off -c '\dt public.*' -c '\d public.oorder' \
    -c '\d public.order_line' | tee "$output_dir/tables.log"

if [[ "${TPCC_LOG_SQL:-1}" == 1 ]]; then
    "${psql[@]}" -c "ALTER DATABASE tpcc_smoke SET log_statement TO 'all'" \
        -c "ALTER DATABASE tpcc_smoke SET log_parameter_max_length TO -1"
fi

"${benchbase[@]}" --execute=true 2>&1 | tee -a "$output_dir/benchbase.log"
printf 'PostgreSQL log: %s/postgres.log\nBenchmark results: %s/results\n' "$output_dir" "$output_dir"

if [[ "${TPCC_LOG_SQL:-1}" == 1 ]]; then
    python3 "$src_dir/min_term/workload.py" "$output_dir/postgres.log" \
        "$pg_bin/psql" "${connection[@]}" -d tpcc_smoke
fi
