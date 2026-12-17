#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
if [[ "${TPCC_IN_CONTAINER:-}" != 1 ]]; then source .env; fi
mode="${1:?Cần prepare, trace hoặc bench}"
out="${TPCC_RESULTS_DIR:-src/result/tpcc_experiments}"
if [[ "$mode" == bench-prepare-all ]]; then
    # Khôi phục các bản sao song song trước khi bắt đầu phần đo có bấm giờ.
    exec 9>"$out/tn2-timed.lock"
    flock 9
    for clients in 4 16; do
        for rep in 1 2 3; do
            bash "$0" bench-prepare newsql "$clients" "$rep" 2>&1 | tee "$out/tn2-newsql_${clients}_${rep}-setup.log" & left=$!
            bash "$0" bench-prepare bpg "$clients" "$rep" 2>&1 | tee "$out/tn2-bpg_${clients}_${rep}-setup.log" & right=$!
            status=0
            wait "$left" || status=1
            wait "$right" || status=1
            if (( status )); then exit "$status"; fi
        done
    done
    exit 0
fi
if [[ "$mode" == run-all ]]; then
    for n in {1..360}; do
        if [[ -s "$out/tn1-validation.json" && -s "$out/newsql-tn2-ready" && -s "$out/bpg-tn2-ready" ]]; then break; fi
        sleep 5
    done
    python -B -c 'import json,sys; data=json.load(open(sys.argv[1])); assert data["transactions"] and not data["different_results"], data' \
        "$out/tn1-validation.json"
    [[ -s "$out/newsql-tn2-ready" && -s "$out/bpg-tn2-ready" ]]
    bash "$0" trace newsql 2>&1 | tee "$out/tn2-trace-newsql.log" & left=$!
    bash "$0" trace bpg 2>&1 | tee "$out/tn2-trace-bpg.log" & right=$!
    wait "$left"
    wait "$right"
    exec bash "$0" bench-all
fi
if [[ "$mode" == bench-all ]]; then
    python -B - "$out" <<'PY'
import json
from pathlib import Path
import sys

directory = Path(sys.argv[1])
tn1 = json.loads((directory / "tn1-validation.json").read_text())
if not tn1["transactions"] or tn1["different_results"]:
    raise ValueError("Cần kết quả TN1 đã đối chiếu")
for layout in ("newsql", "bpg"):
    trace = json.loads((directory / f"{layout}-tn2-routes.json").read_text())
    if trace["transactions"] != tn1["transactions"] or len(trace["sites"]) != tn1["transactions"]:
        raise ValueError(f"TN2 chưa đối chiếu được tập kiểm thử của {layout}")
PY
    for clients in 4 16; do
        for rep in 1 2 3; do
            if (( rep % 2 )); then order=(newsql bpg); else order=(bpg newsql); fi
            for layout in "${order[@]}"; do
                bash "$0" bench "$layout" "$clients" "$rep" 2>&1 | tee "$out/tn2-${layout}_${clients}_${rep}.log"
            done
        done
    done
    python -B - "$out" <<'PY'
import json
from pathlib import Path
import sys

from src.experiments.benchbase_results import summarize

directory = Path(sys.argv[1])
report = directory / "tn2-verified-results.json"
temporary = report.with_suffix(".tmp")
temporary.write_text(json.dumps(summarize(directory), ensure_ascii=False, indent=2) + "\n")
temporary.replace(report)
print("Đã đối chiếu đủ 12 lượt đo với mẫu commit gốc.")
PY
    exit 0
fi
layout="${2:?Cần newsql hoặc bpg}"
[[ "$layout" == newsql || "$layout" == bpg ]]
crdb="postgresql://root@${CRDB_LOCAL_IP:?}:26257"
db_admin="$crdb/defaultdb?sslmode=disable"
tag="${TPCC_RUN_TAG:-}"
[[ "$tag" =~ ^[a-z0-9_]*$ ]]
template="tpcc_initial_tn2_final_$tag$layout"
snapshot="nodelocal://1/tpcc_tn2_$tag$layout"

restore() {
    local receipt="$out/restore-$3.txt"
    local origin="$1 $2"
    if [[ -s "$receipt" ]]; then
        [[ "$(cat "$receipt")" == "$origin" ]]
    else
        psql -X -v ON_ERROR_STOP=1 "$db_admin" -v "source_db=$1" -v "snapshot=$2" -v "new_db=$3" <<'SQL'
RESTORE DATABASE :"source_db" FROM LATEST IN :'snapshot' WITH new_db_name = :'new_db';
SQL
        printf '%s\n' "$origin" > "$receipt"
    fi
    export TN2_FRAGMENT_DSN="$crdb/$3?sslmode=disable"
}

gateway_env() {
    if [[ "${TPCC_IN_CONTAINER:-}" != 1 ]]; then
        export TPCC_GATEWAY_HOST
        TPCC_GATEWAY_HOST="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' ddbm-postgres-1):5432"
        export TPCC_GATEWAY_USER
        TPCC_GATEWAY_USER="$(docker exec ddbm-postgres-1 printenv POSTGRES_USER)"
        export TPCC_GATEWAY_PASSWORD
        TPCC_GATEWAY_PASSWORD="$(docker exec ddbm-postgres-1 printenv POSTGRES_PASSWORD)"
    fi
    export PGHOST="${TPCC_GATEWAY_HOST%:*}" PGPORT="${TPCC_GATEWAY_HOST##*:}" PGUSER="$TPCC_GATEWAY_USER" \
        PGPASSWORD="$TPCC_GATEWAY_PASSWORD"
    export TN2_GATEWAY_DSN="dbname=$1"
}

gateway() {
    gateway_env "$1"
    if [[ "${TPCC_IN_CONTAINER:-}" == 1 ]]; then
        createdb --maintenance-db=tpcc_smoke "$1"
    else
        docker exec ddbm-postgres-1 sh -c 'createdb -U "$POSTGRES_USER" "$1"' sh "$1"
    fi
    shift
    python -B -m src.experiments.benchbase_gateway --fragments tpcc_fragments "$@"
}

read_baseline() {
        read -r base_db base_backup < <(python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(r["database"],r["backup"])' \
            "$out/$layout-baseline.json")
}

case "$mode" in
    prepare)
        read_baseline
        restore "$base_db" "$base_backup" "$template"
        python -B -m src.experiments.deploy_benchbase "$out/$layout-optimized.json"
        python -B -m src.experiments.deploy_benchbase --verify-restored
        psql -X -v ON_ERROR_STOP=1 "$db_admin" -v "template=$template" -v "snapshot=$snapshot" <<'SQL'
BACKUP DATABASE :"template" INTO :'snapshot';
SQL
        printf '%s\n' "$snapshot" > "$out/$layout-tn2-ready"
        ;;
    trace|trace-before)
        stage=tn2
        attempt="${TN2_TRACE_ATTEMPT:-1}"
        [[ "$attempt" =~ ^[1-9][0-9]*$ ]]
        suffix=""
        if [[ "$attempt" != 1 ]]; then suffix="_a$attempt"; fi
        if [[ "$mode" == trace-before ]]; then
            stage=tn1
            read_baseline
            db="${template}_before$suffix"
            suffix="_before$suffix"
            restore "$base_db" "$base_backup" "$db"
            # Tạo cùng giao diện gateway nhưng giữ nguyên các cột ở bảng gốc.
            if [[ ! -e "$out/$db-empty" ]]; then
                python -B -m src.experiments.deploy_benchbase <(echo '{"0":{},"1":{}}')
                touch "$out/$db-empty"
            fi
        elif [[ "${TN2_TRACE_ON_TEMPLATE:-0}" == 1 ]]; then
            # Bản đã backup được dùng riêng để phát lại. Các lượt đo vẫn restore từ backup.
            [[ "$attempt" == 1 && "$(cat "$out/$layout-tn2-ready")" == "$snapshot" ]]
            db="$template"
            suffix="_template"
            export TN2_FRAGMENT_DSN="$crdb/$db?sslmode=disable"
        else
            db="${template}_trace$suffix"
            restore "$template" "$snapshot" "$db"
        fi
        traced="tpcc_gateway_trace_$tag$layout$suffix"
        marker="$out/$db-used"
        if [[ -e "$marker" ]]; then
            [[ "$(cat "$marker")" == checkpoint-v1 ]]
            gateway_env "$traced"
        else
            python -B -m src.experiments.deploy_benchbase --verify-restored
            gateway "$traced" --trace-routes
            printf '%s\n' checkpoint-v1 > "$marker"
        fi
        if [[ -s "$out/captures.txt" ]]; then
            mapfile -t logs < "$out/captures.txt"
            replay_args=(--capture "${logs[@]}" --tune-prefix "$TPCC_TEST_OFFSET" --count "$TPCC_TEST_COUNT")
        else
            mapfile -t logs < <(sed -n 's/^Log SQL: //p' "$out/heldout.log" "$out/heldout-extra.log")
            replay_args=(--capture "${logs[@]}" --tune-prefix 16)
        fi
        python -Bu -m src.experiments.replay_benchbase_routes "${replay_args[@]}" \
            --reference "$out/$layout-sites.json" --output "$out/$layout-$stage-routes.json"
        ;;
    bench|bench-prepare)
        clients="${3:?Cần 4, 8 hoặc 16 client}"
        rep="${4:?Cần số thứ tự lượt đo}"
        [[ "$clients" == 4 || "$clients" == 8 || "$clients" == 16 ]]
        [[ "$rep" =~ ^[1-3]$ ]]
        trial="${layout}_${clients}_${rep}"
        attempt="${TN2_ATTEMPT:-1}"
        [[ "$attempt" =~ ^[1-9][0-9]*$ ]]
        suffix=""
        if [[ "$attempt" != 1 ]]; then suffix="_a$attempt"; fi
        db="tpcc_gateway_benchmark_$tag$trial$suffix"
        marker="$out/tn2-$trial$suffix-prepared"
        if [[ "$mode" == bench-prepare ]]; then
            exec 8>"$marker.lock"
            flock 8
        fi
        if [[ "$mode" == bench ]]; then
            # Một lượt đo không chạy cùng lượt đo hay nhóm restore khác.
            exec 9>"$out/tn2-timed.lock"
            flock 9
            if [[ -s "$out/tn2-$trial.json" ]]; then
                printf 'Đã có kết quả kiểm tra cho %s.\n' "$trial"
                exit 0
            fi
        fi
        [[ ! -e "$marker-used" ]]
        if [[ ! -s "$marker" ]]; then
            restore "$template" "$snapshot" "${template}_${clients}_${rep}$suffix"
            python -B -m src.experiments.deploy_benchbase --verify-restored
            gateway "$db"
            printf '%s\n' "$db" > "$marker"
        fi
        [[ "$(cat "$marker")" == "$db" ]]
        if [[ "$mode" == bench-prepare ]]; then exit 0; fi
        export TN2_FRAGMENT_DSN="$crdb/${template}_${clients}_${rep}$suffix?sslmode=disable"
        python -B - "$out" "$layout" "$trial" <<'PY'
from contextlib import closing
import json
import os
from pathlib import Path
import sys

import psycopg2
from src.experiments.deploy_benchbase import audit_trial_counts

directory = Path(sys.argv[1])
with closing(psycopg2.connect(os.environ["TN2_FRAGMENT_DSN"])) as conn:
    result = audit_trial_counts(conn, directory, sys.argv[2])
(directory / f"tn2-{sys.argv[3]}-snapshot-audit.json").write_text(json.dumps(result))
PY
        mv -- "$marker" "$marker-used"
        gateway_env "$db"
        tmp=$(mktemp -d)
        export TN2_CIDFILE="$tmp/cid"
        cleanup() {
            if [[ -s "$TN2_CIDFILE" ]]; then
                docker stop -t 2 "$(cat "$TN2_CIDFILE")" >/dev/null 2>&1 || true
            fi
            rm -rf -- "$tmp"
        }
        trap cleanup EXIT
        export TN2_BENCHBASE_JAR="$out/benchbase-commits.jar"
        export TN2_TERMINALS="$clients" TN2_SEED="$((900 + rep))"
        export TN2_WARMUP="${TN2_WARMUP:-10}" TN2_DURATION="${TN2_DURATION:-45}" TN2_RATE=unlimited
        timeout 240s bash src/scripts/crdb_tpcc.sh gateway "$db" 2>&1 | tee "$out/tn2-$trial-benchbase.log"
        python -B -m src.experiments.benchbase_results "$out/tn2-$trial-benchbase.log" \
            "$out/tn2-$trial.json" "$layout" "$clients" "$rep"
        ;;
    *)
        printf 'Dùng %s {prepare|trace|bench|bench-all|bench-prepare-all} [newsql|bpg]\n' "$0" >&2
        exit 2
        ;;
esac
