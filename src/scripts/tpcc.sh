#!/usr/bin/env bash
set -euo pipefail

src_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
bench_dir="${BENCHBASE_DIR:-$src_dir/benchbase-tpcc/target/benchbase-postgres}"
result_dir="$src_dir/result"
pg_port="${PGPORT:-55432}"

# cac thong so cua luot chay tpc-c
warehouses="${TPCC_WAREHOUSES:-2}"
terminals="${TPCC_TERMINALS:-4}"
duration="${TPCC_DURATION:-15}"
rate="${TPCC_RATE:-10}"

resolve_java() {
    local candidate="${JAVA_HOME:+$JAVA_HOME/bin/java}"
    if [[ -n "$candidate" && -x "$candidate" ]]; then
        printf '%s\n' "$candidate"
        return 0
    fi
    if command -v java >/dev/null 2>&1; then
        command -v java
        return 0
    fi
    if [[ -x "$HOME/jdks/temurin-23/bin/java" ]]; then
        printf '%s\n' "$HOME/jdks/temurin-23/bin/java"
        return 0
    fi
    return 1
}

resolve_pg_bin() {
    if [[ -n "${PG_BIN:-}" ]]; then
        printf '%s\n' "$PG_BIN"
        return 0
    fi
    if command -v initdb >/dev/null 2>&1; then
        dirname -- "$(command -v initdb)"
        return 0
    fi
    ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -n 1 || true
}

java_bin="$(resolve_java || true)"
if [[ ! -r "$bench_dir/benchbase.jar" || -z "$java_bin" || ! -x "$java_bin" ]]; then
    printf 'TPC-C requires BenchBase (benchbase.jar) and Java.\n' >&2
    exit 1
fi

mode=""
pg_bin="$(resolve_pg_bin || true)"
if [[ -n "${PGHOST:-}" ]]; then
    mode="remote"
elif [[ -n "$pg_bin" && -x "$pg_bin/initdb" ]]; then
    mode="local"
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    mode="docker"
else
    printf 'TPC-C requires PostgreSQL server tools, PGHOST, or a running Docker daemon.\n' >&2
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
docker_cid=""

cleanup() {
    if [[ -n "$docker_cid" ]]; then
        docker rm -f "$docker_cid" > "$output_dir/postgres-stop.log" 2>&1 || true
    elif [[ "$mode" == "local" && -f "$db_dir/data/postmaster.pid" ]]; then
        "$pg_bin/pg_ctl" -D "$db_dir/data" -w -m fast stop > "$output_dir/postgres-stop.log" 2>&1 || return
    fi
    rm -rf -- "$db_dir"
}
trap cleanup EXIT

mkdir -- "$output_dir/results"
pg_host="127.0.0.1"
pg_user="${PGUSER:-benchbase}"
pg_db="${PGDATABASE:-tpcc_smoke}"
if [[ "$mode" == "remote" ]]; then
    pg_host="$PGHOST"
    pg_password="${PGPASSWORD:-benchbase_tpcc_pass}"
else
    pg_password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
fi
printf '%s\n' "$pg_password" > "$db_dir/postgres.password"

cd -- "$bench_dir"
python3 - "$db_dir" "$pg_host" "$pg_port" "$pg_user" "$pg_password" "$pg_db" "$warehouses" "$terminals" "$duration" "$rate" <<'PY'
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

db_dir, host, port, user, password, dbname, warehouses, terminals, duration, rate = sys.argv[1:]
config = ET.parse("config/postgres/sample_tpcc_config.xml")
for key, value in {
    "url": f"jdbc:postgresql://{host}:{port}/{dbname}?sslmode=disable&reWriteBatchedInserts=true",
    "username": user,
    "password": password,
    "scalefactor": warehouses,
    "terminals": terminals,
    "works/work/time": duration,
    "works/work/rate": rate,
}.items():
    config.find(key).text = value
config.write(Path(db_dir) / "tpcc.xml", encoding="utf-8", xml_declaration=True)
PY

if [[ "$mode" == "remote" ]]; then
    export PGPASSWORD="$pg_password"
    psql=(psql -X -v ON_ERROR_STOP=1 -h "$pg_host" -p "$pg_port" -U "$pg_user" -d "$pg_db")
    pg_dump_cmd=(pg_dump --schema-only --no-owner --no-privileges -h "$pg_host" -p "$pg_port" -U "$pg_user" "$pg_db")
    "${psql[@]}" -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" >/dev/null
elif [[ "$mode" == "docker" ]]; then
    printf 'Using Docker postgres:16-alpine on port %s...\n' "$pg_port"
    docker_cid="$(docker run -d --rm \
        -p "127.0.0.1:${pg_port}:5432" \
        -e "POSTGRES_USER=${pg_user}" \
        -e "POSTGRES_PASSWORD=${pg_password}" \
        -e "POSTGRES_DB=${pg_db}" \
        postgres:16-alpine \
        -c "log_line_prefix=%m [%p] ")"
    for _ in $(seq 1 30); do
        if docker exec "$docker_cid" pg_isready -U "$pg_user" -d "$pg_db" >/dev/null 2>&1; then
            break
        fi
        sleep 1
    done
    psql=(docker exec -i "$docker_cid" psql -X -v ON_ERROR_STOP=1 -U "$pg_user" -d "$pg_db")
    pg_dump_cmd=(docker exec "$docker_cid" pg_dump --schema-only --no-owner --no-privileges -U "$pg_user" "$pg_db")
else
    mkdir -- "$db_dir/socket"
    "$pg_bin/initdb" -D "$db_dir/data" -U "$pg_user" --auth-local=trust \
        --auth-host=scram-sha-256 --pwfile="$db_dir/postgres.password" > "$output_dir/initdb.log"
    "$pg_bin/pg_ctl" -D "$db_dir/data" -l "$output_dir/postgres.log" -w -t 10 \
        -o "-h 127.0.0.1 -p $pg_port -k $db_dir/socket" start
    connection=(-h "$db_dir/socket" -p "$pg_port" -U "$pg_user")
    "$pg_bin/createdb" "${connection[@]}" "$pg_db"
    psql=("$pg_bin/psql" -X -v ON_ERROR_STOP=1 "${connection[@]}" -d "$pg_db")
    pg_dump_cmd=("$pg_bin/pg_dump" --schema-only --no-owner --no-privileges "${connection[@]}" "$pg_db")
fi

printf 'Logs and results: %s\n' "$output_dir"
benchbase=("$java_bin" -jar benchbase.jar -b tpcc -c "$db_dir/tpcc.xml" -d "$output_dir/results")

"${benchbase[@]}" --create=true --load=true 2>&1 | tee "$output_dir/benchbase.log"
"${pg_dump_cmd[@]}" > "$output_dir/schema.sql"
"${psql[@]}" -P pager=off -c '\dt public.*' -c '\d public.oorder' \
    -c '\d public.order_line' | tee "$output_dir/tables.log"

if [[ "${TPCC_LOG_SQL:-1}" == 1 ]]; then
    "${psql[@]}" -c "ALTER DATABASE ${pg_db} SET log_statement TO 'all'" \
        -c "ALTER DATABASE ${pg_db} SET log_parameter_max_length TO -1"
fi

"${benchbase[@]}" --execute=true 2>&1 | tee -a "$output_dir/benchbase.log"
if [[ "$mode" == "docker" ]]; then
    docker logs "$docker_cid" > "$output_dir/postgres.log" 2>&1
elif [[ "$mode" == "remote" ]]; then
    "${psql[@]}" -c "ALTER DATABASE ${pg_db} SET log_statement TO 'none'" >/dev/null
    if [[ -n "${PG_LOG_PATH:-}" && -f "$PG_LOG_PATH" ]]; then
        cp "$PG_LOG_PATH" "$output_dir/postgres.log"
    fi
fi
chmod -R a+rX "$output_dir"
printf 'PostgreSQL log: %s/postgres.log\nBenchmark results: %s/results\n' "$output_dir" "$output_dir"

if [[ "${TPCC_LOG_SQL:-1}" == 1 ]]; then
    python3 "$src_dir/min_term/workload.py" "$output_dir/postgres.log" "${psql[@]}"
    chmod -R a+rX "$output_dir"
fi
