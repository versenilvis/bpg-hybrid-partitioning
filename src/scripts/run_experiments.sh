#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
umask 077
out="${TPCC_MATRIX_DIR:-src/result/tpcc_matrix}"
mkdir -p "$out"
export TPCC_MATRIX_DIR="$(realpath "$out")"
if [[ "${1:-}" == status ]]; then
    cat "$out/status.txt"
    tail -n 8 "$out/run.log"
    python -B -m src.experiments.elapsed "$out"
    exit
fi
if [[ "${1:-}" == background ]]; then
    shift
    unit="tpcc-experiments"
    systemd-run --user --collect --unit="$unit" --working-directory="$PWD" \
        --setenv="PATH=$PATH" --setenv="TPCC_MATRIX_DIR=$TPCC_MATRIX_DIR" \
        /usr/bin/systemd-inhibit --what=sleep --mode=block --why="Đang đo TPC-C trên hai máy" \
        /bin/bash "$PWD/src/scripts/run_experiments.sh" "$@"
    printf 'Xem tiến độ bằng bash src/scripts/run_experiments.sh status\n'
    exit
fi
exec 7>src/result/.tpcc-matrix.lock
flock -n 7 || { echo 'Đang có một đợt đo khác.' >&2; exit 1; }
if [[ "${TPCC_IN_CONTAINER:-}" != 1 ]]; then
    set -a
    source .env
    set +a
fi
export PYTHONPATH="$TPCC_MATRIX_DIR/deps${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONHASHSEED=0 PGCONNECT_TIMEOUT=15
python -Bu -m src.experiments.run_matrix "$@" 2>&1 | tee -a "$out/run.log"
