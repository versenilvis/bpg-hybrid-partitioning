#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
if [[ -f "$repo_root/.env" ]]; then
    set -a
    # shellcheck source=/dev/null
    source "$repo_root/.env"
    set +a
fi

local_ip="${CRDB_LOCAL_IP:-$(tailscale ip -4 2>/dev/null | head -n 1)}"
warehouses="${TPCC_WAREHOUSES:-2}"
terminals="${TPCC_TERMINALS:-4}"
duration="${TPCC_CRDB_DURATION:-30}"
rate="${TPCC_CRDB_RATE:-unlimited}"
app_image="${APP_IMAGE:-ddbm-app:latest}"

if [[ -z "$local_ip" ]]; then
    printf 'Khong tim thay CRDB_LOCAL_IP\n' >&2
    exit 1
fi

cmd="${1:-}"
algo="${2:-bpg}"

run_benchbase() {
    local action_flags="$1"
    local out_dir="$2"
    local database="${3:-tpcc}"
    local query_mode="${4:-}"
    local jar=/opt/benchbase/benchbase.jar
    local output=/tmp/crdb_out
    local launcher=()
    mkdir -p "$repo_root/$out_dir"
    if [[ "${TPCC_IN_CONTAINER:-}" == 1 ]]; then
        output="$repo_root/$out_dir"
        if [[ "$cmd" == gateway || "$cmd" == load ]]; then jar=/opt/benchbase/benchbase-commits.jar; fi
    else
        launcher=(docker run --rm --network host -u "$(id -u):$(id -g)"
            -e TPCC_GATEWAY_HOST -e TPCC_GATEWAY_USER -e TPCC_GATEWAY_PASSWORD)
        if [[ "$cmd" == gateway && -n "${TN2_BENCHBASE_JAR:-}" ]]; then
            launcher+=(-v "$(realpath "$TN2_BENCHBASE_JAR"):$jar:ro")
        fi
        if [[ "$cmd" == gateway && -n "${TN2_CIDFILE:-}" ]]; then
            launcher+=(--cidfile "$TN2_CIDFILE")
        fi
        launcher+=(-v "$repo_root/$out_dir:$output" "$app_image")
    fi
    "${launcher[@]}" bash -c "
            set -eo pipefail
            cd /opt/benchbase
            python3 - <<PY
import xml.etree.ElementTree as ET
import os
config = ET.parse('config/postgres/sample_tpcc_config.xml')
gateway = '${cmd}' == 'gateway'
endpoint = os.environ['TPCC_GATEWAY_HOST'] if gateway else '${local_ip}:26257'
for key, value in {
    'url': f'jdbc:postgresql://{endpoint}/${database}?sslmode=disable&reWriteBatchedInserts=true${query_mode}',
    'username': os.environ['TPCC_GATEWAY_USER'] if gateway else 'root',
    'password': os.environ['TPCC_GATEWAY_PASSWORD'] if gateway else '',
    'scalefactor': '${warehouses}',
    'terminals': '${terminals}',
    'works/work/time': '${duration}',
    'works/work/rate': '${rate}',
}.items():
    config.find(key).text = value
if gateway:
    ET.SubElement(config.find('works/work'), 'warmup').text = '${TN2_WARMUP:-0}'
    ET.SubElement(config.getroot(), 'randomSeed').text = '${TN2_SEED:-42}'
config.write('/tmp/tpcc_crdb.xml', encoding='utf-8', xml_declaration=True)
PY
            java_opts=()
            if [[ '${database}' == tpcc_initial_* ]]; then
                # Thu câu SQL và tham số ở kết nối BenchBase, chỉ cho lượt chạy này.
                formatter=SimpleFormatter
                if [[ '${cmd}' == capture ]]; then formatter=XMLFormatter; fi
                cat >/tmp/tpcc-jdbc.properties <<PROPERTIES
handlers=java.util.logging.FileHandler
.level=OFF
org.postgresql.level=FINEST
java.util.logging.FileHandler.level=FINEST
java.util.logging.FileHandler.pattern=$output/jdbc.log
java.util.logging.FileHandler.formatter=java.util.logging.\${formatter}
PROPERTIES
                java_opts+=(-Djava.util.logging.config.file=/tmp/tpcc-jdbc.properties)
            fi
            java \"\${java_opts[@]}\" -jar '${jar}' -b tpcc -c /tmp/tpcc_crdb.xml -d $output/results ${action_flags} 2>&1 | tee $output/benchbase.log
        "
}

case "$cmd" in
    sample|capture|gateway)
        # Sinh một lượt giao dịch mới trên bản sao đã chia, dùng đúng các giao dịch BenchBase.
        database="${2:-}"
        if [[ "$cmd" == gateway && "$database" =~ ^tpcc_gateway_[a-z0-9_]+$ ]]; then
            : "${TPCC_GATEWAY_HOST:?Cần địa chỉ PostgreSQL}" "${TPCC_GATEWAY_USER:?Cần user PostgreSQL}" \
                "${TPCC_GATEWAY_PASSWORD:?Cần mật khẩu PostgreSQL}"
        elif [[ "$cmd" == gateway || ! "$database" =~ ^tpcc_initial_[a-z0-9_]+$ ]]; then
            printf 'Usage: %s {sample|capture} tpcc_initial_<layout> hoặc gateway tpcc_gateway_<layout>\n' "$0" >&2
            exit 1
        fi
        if [[ "$cmd" != gateway ]]; then
            duration="${TPCC_SAMPLE_DURATION:-25}"
            rate="${TPCC_SAMPLE_RATE:-4}"
        else
            terminals="${TN2_TERMINALS:-4}"
            duration="${TN2_DURATION:-30}"
            rate="${TN2_RATE:-unlimited}"
        fi
        query_mode=""
        if [[ "$cmd" == capture ]]; then
            # Mỗi warehouse có một terminal, log XML giữ mã thread để tách giao dịch.
            terminals="$warehouses"
            query_mode="&preferQueryMode=simple"
        fi
        out_dir="$(mktemp -d "$repo_root/src/result/${database}.XXXXXXXX")"
        run_benchbase "--execute=true" "${out_dir#"$repo_root/"}" "$database" "$query_mode"
        printf 'Log giao dịch: %s/results\n' "$out_dir"
        if [[ "$cmd" != gateway ]]; then
            printf 'Log SQL: %s/jdbc.log\n' "$out_dir"
        fi
        ;;
    load)
        if [[ "${TPCC_IN_CONTAINER:-}" == 1 ]]; then
            # Chỉ tạo database mới. Không xoá tpcc hoặc snapshot của người dùng.
            admin=(psql -X -v ON_ERROR_STOP=1 "postgresql://root@$local_ip:26257/defaultdb?sslmode=disable")
            "${admin[@]}" -c "CREATE DATABASE tpcc" \
                -c "ALTER DATABASE tpcc CONFIGURE ZONE USING num_replicas = 1, constraints = '[+site=1]'"
            run_benchbase "--create=true --load=true" "src/result/crdb_load"
            counts=$("${admin[@]}" -At -c "SELECT
                (SELECT count(*) FROM tpcc.public.warehouse),
                (SELECT count(*) FROM tpcc.public.district),
                (SELECT count(*) FROM tpcc.public.customer),
                (SELECT count(*) FROM tpcc.public.history),
                (SELECT count(*) FROM tpcc.public.item),
                (SELECT count(*) FROM tpcc.public.stock),
                (SELECT count(*) FROM tpcc.public.oorder),
                (SELECT count(*) FROM tpcc.public.new_order),
                (SELECT count(*) FROM tpcc.public.order_line)")
            [[ "$counts" =~ ^2\|20\|60000\|60000\|100000\|200000\|60000\|18000\|([0-9]+)$ &&
               "${BASH_REMATCH[1]}" -ge 300000 && "${BASH_REMATCH[1]}" -le 900000 ]] || {
                echo "Dữ liệu TPC-C chưa đủ, không tạo snapshot: $counts" >&2
                exit 1
            }
            "${admin[@]}" -c "BACKUP DATABASE tpcc INTO 'nodelocal://1/tpcc_clean'" \
                -c "ALTER DATABASE tpcc CONFIGURE ZONE USING num_replicas = 1, constraints = '[]'"
            exit
        fi
        # tam ep ve site=1 (arch) luc nap 200k+ dong cho nhanh, xong chup snapshot sach
        docker exec crdb-site1 rm -rf /cockroach/cockroach-data/extern/tpcc_clean
        docker exec crdb-site1 cockroach sql --insecure --host="${local_ip}:26257" -e "
            DROP DATABASE IF EXISTS tpcc CASCADE;
            CREATE DATABASE tpcc;
            ALTER DATABASE tpcc CONFIGURE ZONE USING num_replicas = 1, constraints = '[+site=1]';
        "
        run_benchbase "--create=true --load=true" "src/result/crdb_load"
        docker exec crdb-site1 cockroach sql --insecure --host="${local_ip}:26257" -e "
            BACKUP DATABASE tpcc INTO 'nodelocal://1/tpcc_clean';
            ALTER DATABASE tpcc CONFIGURE ZONE USING num_replicas = 1, constraints = '[]';
        "
        ;;
    restore)
        docker exec crdb-site1 cockroach sql --insecure --host="${local_ip}:26257" -e "
            DROP DATABASE IF EXISTS tpcc CASCADE;
            RESTORE DATABASE tpcc FROM LATEST IN 'nodelocal://1/tpcc_clean';
            ALTER DATABASE tpcc CONFIGURE ZONE USING num_replicas = 1, constraints = '[]';
        "
        ;;
    bench)
        out_dir="src/result/crdb_${algo}"
        rm -rf "${repo_root:?}/${out_dir:?}"
        run_benchbase "--execute=true" "$out_dir"
        python3 - "$repo_root/$out_dir/results" <<'PY'
import json, sys
from pathlib import Path
results_dir = Path(sys.argv[1])
summary_file = sorted(results_dir.glob("*.summary.json"))[-1]
data = json.loads(summary_file.read_text(encoding="utf-8"))
lat = data.get("Latency Distribution", {})
print("=== KET QUA COCKROACHDB ===")
print(f"Summary      : {summary_file.name}")
print(f"Throughput   : {data.get('Throughput (requests/second)', 0):.2f} req/s")
print(f"Goodput      : {data.get('Goodput (requests/second)', 0):.2f} req/s")
print(f"Avg Latency  : {lat.get('Average Latency (microseconds)', 0) / 1000:.2f} ms")
print(f"p95 Latency  : {lat.get('95th Percentile Latency (microseconds)', 0) / 1000:.2f} ms")
print(f"p99 Latency  : {lat.get('99th Percentile Latency (microseconds)', 0) / 1000:.2f} ms")
PY
        ;;
    compare)
        # neu chua co snapshot sach thi nap 1 lan
        if ! docker exec crdb-site1 test -d /cockroach/cockroach-data/extern/tpcc_clean; then
            "$0" load
        fi
        for name in bpg algo5; do
            "$0" restore
            docker run --rm --network host \
                -e CRDB_LOCAL_IP="$local_ip" -e TPCC_WAREHOUSES="$warehouses" \
                -v "$repo_root/src:/app/src" "$app_image" \
                python3 -B src/BPG/crdb_partition.py --algo "$name"
            "$0" bench "$name"
        done
        docker run -i --rm --network none -v "$repo_root/src:/app/src" "$app_image" python3 -B - <<'PY'
import json
from pathlib import Path
from prettytable import PrettyTable

table = PrettyTable()
table.field_names = ["Algo", "Throughput (req/s)", "Goodput (req/s)", "Avg (ms)", "p95 (ms)", "p99 (ms)"]
for name in ("bpg", "algo5"):
    files = sorted(Path(f"/app/src/result/crdb_{name}/results").glob("*.summary.json"))
    data = json.loads(files[-1].read_text(encoding="utf-8"))
    lat = data.get("Latency Distribution", {})
    table.add_row([
        name.upper(),
        f"{data.get('Throughput (requests/second)', 0):.2f}",
        f"{data.get('Goodput (requests/second)', 0):.2f}",
        f"{lat.get('Average Latency (microseconds)', 0) / 1000:.2f}",
        f"{lat.get('95th Percentile Latency (microseconds)', 0) / 1000:.2f}",
        f"{lat.get('99th Percentile Latency (microseconds)', 0) / 1000:.2f}",
    ])
print("\n=== SO SANH BPG VS ALGO 5 TREN COCKROACHDB ===")
print(table)
PY
        ;;
    *)
        printf 'Usage: %s {load|restore|bench [bpg|algo5]|compare|sample tpcc_initial_<layout>|capture tpcc_initial_<db>|gateway tpcc_gateway_<layout>}\n' "$0" >&2
        exit 1
        ;;
esac
