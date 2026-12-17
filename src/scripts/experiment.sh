#!/usr/bin/env bash
# Điểm vào duy nhất cho bộ đo trong Docker. Không cần Docker socket.
set -euo pipefail
cd /app
umask 077
action="${1:-plan}"
if (( $# )); then shift; fi
case "$action" in
    plan) exec python -Bu -m src.experiments.run_matrix --plan "$@" ;;
    status) exec bash src/scripts/run_experiments.sh status ;;
    check|load|run) ;;
    *) echo "Usage: experiment.sh {plan|check|load|run|status}" >&2; exit 2 ;;
esac

[[ "$CRDB_LOCAL_IP" =~ ^[a-zA-Z0-9.-]+$ ]] || { echo "Địa chỉ site 1 không hợp lệ" >&2; exit 2; }
admin="postgresql://root@$CRDB_LOCAL_IP:26257/defaultdb?sslmode=disable"
nodes=$(psql -XAt -v ON_ERROR_STOP=1 "$admin" -c \
    "SELECT node_id, locality_raw, is_live FROM information_schema.crdb_nodes ORDER BY node_id")
printf '%s\n' "$nodes"
[[ "$nodes" == $'1|site=1|YES\n2|site=2|YES' ]] || {
    echo "Cần đúng hai node đang hoạt động, node 1 tại site 1 và node 2 tại site 2." >&2
    exit 1
}
PGPASSWORD="$TPCC_GATEWAY_PASSWORD" psql -X -v ON_ERROR_STOP=1 \
    -h "${TPCC_GATEWAY_HOST%:*}" -p "${TPCC_GATEWAY_HOST##*:}" \
    -U "$TPCC_GATEWAY_USER" -d tpcc_smoke -c 'SELECT current_database()'
test -s /opt/benchbase/benchbase-commits.jar
case "$action" in
    check) echo 'Đã kết nối CockroachDB và PostgreSQL.' ;;
    load)
        exec 7>src/result/.tpcc-matrix.lock
        flock -n 7 || { echo 'Đang chạy thực nghiệm.' >&2; exit 1; }
        exec bash src/scripts/crdb_tpcc.sh load ;;
    run) exec bash src/scripts/run_experiments.sh "$@" ;;
esac
