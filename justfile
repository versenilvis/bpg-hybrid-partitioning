set dotenv-load := true

# chay pipeline mo phong chinh
run:
    @python -B src/main.py

# chay toan bo suite 115 unit tests
test:
    -@python -B test/full_test.py

# chay rieng tung bo test
test-bpg:
    -@python -B test/test_bpg.py

test-first:
    -@python -B test/test_first_partitioning.py

test-unbalanced:
    -@python -B test/test_unbalanced_graph.py

test-mincut:
    -@python -B test/test_min_cut_graph.py

test-partitioning:
    -@python -B test/test_partitioning.py

# dong goi wheel va source distribution
build: clean
    @python -m build

# chay qua docker compose
docker-build:
    @docker compose build

docker-tpcc:
    @docker compose run --rm app ./src/scripts/tpcc.sh

docker-datablock:
    @docker compose run --rm app ./src/scripts/datablock.sh

docker-bench:
    @docker compose run --rm --no-deps app python3 -B src/BPG/benchmark_tpcc.py

docker-matrix:
    @docker compose run --rm --no-deps app python3 -B src/BPG/create_matrix.py

docker-bpg:
    @docker compose run --rm --no-deps app python3 -B src/BPG/run_bpg.py

docker-heatgraph:
    @docker compose run --rm --no-deps app python3 -B src/newsql/run_partitioning.py

docker-all: docker-tpcc docker-datablock docker-matrix docker-bench docker-heatgraph

# quan ly cum cockroachdb 2 node (local + vps)
crdb-up:
    @./src/scripts/crdb.sh up

crdb-status:
    @./src/scripts/crdb.sh status

crdb-down:
    @./src/scripts/crdb.sh down

crdb-reset:
    @./src/scripts/crdb.sh reset

# tạo lại database tpcc (num_replica = 1) và nạp dữ liệu TPCC
crdb-load:
    @./src/scripts/crdb_tpcc.sh load

# khôi phục snapshot dữ liệu TPC-C sạch để bench công bằng trên cùng 1 tập dữ liệu
crdb-restore:
    @./src/scripts/crdb_tpcc.sh restore

# algo="bpg" hoặc algo="algo5"
# Ví dụ: just crdb-partition bpg
# áp label_vector của BPG/Algo 5 thành PARTITION BY + CONFIGURE ZONE lên các bảng TPC-C
crdb-partition algo="bpg":
    @docker run --rm --network host -e CRDB_LOCAL_IP -e TPCC_WAREHOUSES -v "$(pwd)/src:/app/src" ddbm-app:latest python3 -B src/BPG/crdb_partition.py --algo {{algo}}

# chạy BenchBase TPC-C đo Throughput (req/s) và Latency (avg, p95, p99)
crdb-bench algo="bpg":
    @./src/scripts/crdb_tpcc.sh bench {{algo}}

# chay 1 lenh so sanh truc tiep BPG vs Algo 5 tren cung snapshot sach
crdb-compare:
    @./src/scripts/crdb_tpcc.sh compare

crdb-ranges:
    @docker exec crdb-site1 cockroach sql --insecure --host="$CRDB_LOCAL_IP:26257" -d tpcc -e "SELECT replica_localities, count(*) AS ranges FROM [SHOW RANGES FROM DATABASE tpcc] GROUP BY replica_localities ORDER BY replica_localities;" --format=table

docker-test:
    @docker compose run --rm --no-deps app python -B test/full_test.py

bench: docker-matrix docker-bench docker-heatgraph

# day package len pypi
publish: build
    @python -m twine upload dist/*

# don dep cache python va file build
clean:
    @rm -rf build dist *.egg-info src/*.egg-info
    @find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
    @find . -type f -name "*.pyc" -delete 2>/dev/null || true
