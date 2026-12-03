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
    mkdir -p "$repo_root/$out_dir"
    docker run --rm --network host \
        -u "$(id -u):$(id -g)" \
        -v "$repo_root/$out_dir:/tmp/crdb_out" \
        "$app_image" bash -c "
            set -e
            cd /opt/benchbase
            python3 - <<PY
import xml.etree.ElementTree as ET
config = ET.parse('config/postgres/sample_tpcc_config.xml')
for key, value in {
    'url': 'jdbc:postgresql://${local_ip}:26257/tpcc?sslmode=disable&reWriteBatchedInserts=true',
    'username': 'root',
    'password': '',
    'scalefactor': '${warehouses}',
    'terminals': '${terminals}',
    'works/work/time': '${duration}',
    'works/work/rate': '${rate}',
}.items():
    config.find(key).text = value
config.write('/tmp/tpcc_crdb.xml', encoding='utf-8', xml_declaration=True)
PY
            java -jar benchbase.jar -b tpcc -c /tmp/tpcc_crdb.xml -d /tmp/crdb_out/results ${action_flags} 2>&1 | tee /tmp/crdb_out/benchbase.log
        "
}

case "$cmd" in
    load)
        # tam ep ve site=1 (arch) luc nap 200k+ dong cho nhanh, xong tra ve mac dinh
        docker exec crdb-site1 cockroach sql --insecure --host="${local_ip}:26257" -e "
            DROP DATABASE IF EXISTS tpcc CASCADE;
            CREATE DATABASE tpcc;
            ALTER DATABASE tpcc CONFIGURE ZONE USING num_replicas = 1, constraints = '[+site=1]';
        "
        run_benchbase "--create=true --load=true" "src/result/crdb_load"
        docker exec crdb-site1 cockroach sql --insecure --host="${local_ip}:26257" -e "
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
    *)
        printf 'Usage: %s {load|bench [bpg|algo5]}\n' "$0" >&2
        exit 1
        ;;
esac
