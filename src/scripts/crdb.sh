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
vps_user="${CRDB_VPS_USER:?Thieu CRDB_VPS_USER trong .env}"
vps_host="${CRDB_VPS_HOST:?Thieu CRDB_VPS_HOST trong .env}"
image="${CRDB_IMAGE:-cockroachdb/cockroach:latest}"
join_addrs="${local_ip}:26257,${vps_host}:26257"

if [[ -z "$local_ip" ]]; then
    printf 'Khong tim thay IP Tailscale local (set CRDB_LOCAL_IP trong .env)\n' >&2
    exit 1
fi

cmd="${1:-status}"

case "$cmd" in
    up)
        docker rm -f crdb-site1 >/dev/null 2>&1 || true
        docker run -d --name crdb-site1 --restart unless-stopped \
            --network host \
            -v crdb_site1:/cockroach/cockroach-data \
            "$image" start \
            --insecure \
            --locality=site=1 \
            --listen-addr=0.0.0.0:26257 \
            --advertise-addr="${local_ip}:26257" \
            --http-addr=0.0.0.0:8080 \
            --join="$join_addrs"

        ssh "${vps_user}@${vps_host}" "
            docker rm -f crdb-site2 >/dev/null 2>&1 || true
            docker run -d --name crdb-site2 --restart unless-stopped \
                -p 26257:26257 -p 8080:8080 \
                -v crdb_site2:/cockroach/cockroach-data \
                ${image} start \
                --insecure \
                --locality=site=2 \
                --listen-addr=0.0.0.0:26257 \
                --advertise-addr=${vps_host}:26257 \
                --http-addr=0.0.0.0:8080 \
                --join=${join_addrs}
        "

        sleep 3
        docker exec crdb-site1 cockroach init --insecure --host="${local_ip}:26257" >/dev/null 2>&1 || true
        docker exec crdb-site1 cockroach sql --insecure --host="${local_ip}:26257" \
            -e "ALTER RANGE default CONFIGURE ZONE USING num_replicas = 1;"
        docker exec crdb-site1 cockroach node status --insecure --host="${local_ip}:26257" --format=table
        ;;
    status)
        docker exec crdb-site1 cockroach node status --insecure --host="${local_ip}:26257" --format=table
        ;;
    down)
        docker rm -f crdb-site1 >/dev/null 2>&1 || true
        ssh "${vps_user}@${vps_host}" "docker rm -f crdb-site2 >/dev/null 2>&1 || true"
        ;;
    reset)
        docker rm -f crdb-site1 >/dev/null 2>&1 || true
        docker volume rm crdb_site1 >/dev/null 2>&1 || true
        ssh "${vps_user}@${vps_host}" "docker rm -f crdb-site2 >/dev/null 2>&1 || true; docker volume rm crdb_site2 >/dev/null 2>&1 || true"
        exec "$0" up
        ;;
    *)
        printf 'Usage: %s {up|status|down|reset}\n' "$0" >&2
        exit 1
        ;;
esac
