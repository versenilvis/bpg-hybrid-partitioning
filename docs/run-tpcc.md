# Thực nghiệm TPC-C trên hai máy

Hướng dẫn này dành cho quy trình cũ chạy Python trực tiếp trên Linux. Nếu chạy bằng Docker Compose, chọn [hướng dẫn theo hệ điều hành](../README.md).

## Chuẩn bị máy A

Sau khi dựng cụm, đặt biến `A` bằng lệnh `A="$(tailscale ip -4 | head -1)"`.

Máy B chỉ cần giữ node đang chạy. Trên A, cài Git, Python 3.10 trở lên, mô-đun `venv`, `psql` và `flock`. Ví dụ trên Ubuntu 24.04 với bản clone mới.

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv postgresql-client util-linux
git clone https://github.com/versenilvis/bpg-hybrid-partitioning.git
cd bpg-hybrid-partitioning
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

Nếu đã cài dự án, chỉ cần vào thư mục dự án và kích hoạt lại môi trường Python. Chuẩn bị gateway PostgreSQL và BenchBase trên A.

```bash
cp -n .env.example .env
grep -q '^CRDB_LOCAL_IP=' .env || printf '\nCRDB_LOCAL_IP=%s\n' "$A" >> .env
chmod 600 .env
git clone --depth 1 https://github.com/cmu-db/benchbase.git src/benchbase-tpcc
docker compose -p ddbm up -d --wait postgres
docker compose -p ddbm build app
bash src/scripts/run_experiments.sh --plan
```

Nếu đã có `.env`, kiểm tra `CRDB_LOCAL_IP` là IP của A. Tên dự án Compose `ddbm` giúp script tìm đúng `ddbm-postgres-1` và `ddbm-app:latest`. Mật khẩu mẫu PostgreSQL chỉ dùng trong mạng Docker thử nghiệm. Lệnh `--plan` chỉ in kế hoạch.

**Chỉ chạy lệnh sau khi cần tạo dữ liệu thử mới.** Lệnh này xoá database `tpcc` và snapshot `tpcc_clean` cũ. Kiểm tra cụm có quyền sử dụng tính năng sao lưu và khôi phục trước khi chạy.

```bash
bash src/scripts/crdb_tpcc.sh load
```

## Chạy tự động nhiều cấu hình

[Xem kết quả 72 lượt đo và cách phân biệt hai cách đếm site](tpcc-workload-matrix.md)
[Kiểm thử lại gateway trên một cấu hình, W0=20 và W1=16](tpcc-gateway-pilot.md)

Đợt đo cũ dùng dấu vết CockroachDB cho TN1. Bản mới phát lại cùng giao dịch qua gateway ở cả TN1 và TN2, so sánh kết quả SQL với bản gốc. TN1 dùng bảng nguyên dòng và hai bảng mảnh trống. TN2 dùng các mảnh đã triển khai. Chỉ số liên máy đếm site của dữ liệu gateway ghi nhận, có thể phụ thuộc vào vị trí thực hiện điều kiện lọc SQL.

Nếu đã có kết quả cũ, đặt `export TPCC_MATRIX_DIR=src/result/tpcc_matrix_v2` trước khi chạy để giữ riêng đợt mới. Lượt không có giao dịch thành công vẫn được tính vào TPS nếu chạy đủ thời gian. Báo cáo ẩn p95 khi có lượt dưới 20 mẫu vì p95 khi đó trùng với độ trễ lớn nhất.

Từ thư mục gốc trên máy chính, dùng Python đã cài các phụ thuộc trong `pyproject.toml`, Docker, `psql`, `flock` và `.env` có `CRDB_LOCAL_IP`. Cần cụm CockroachDB với node 1 ở site 1, node 2 ở site 2, snapshot hai warehouse `nodelocal://1/tpcc_clean`, gateway `ddbm-postgres-1`, image `ddbm-app:latest` và mã nguồn BenchBase trong `src/benchbase-tpcc`.

```bash
bash src/scripts/run_experiments.sh --plan
bash src/scripts/run_experiments.sh background
bash src/scripts/run_experiments.sh status
```

Lệnh `background` dùng systemd của người dùng và chặn tự ngủ trong lúc chạy. Có thể tắt màn hình và đóng terminal khi vẫn đăng nhập. Bỏ `background` để chạy trực tiếp. Sau khi bị ngắt, chạy lại cùng lệnh để tiếp tục. Các bước lỗi được thử tối đa ba lần. Lượt đo dang dở dùng bản sao mới khi chạy lại. Mỗi lượt khôi phục một database riêng, cần theo dõi dung lượng trống trên cả hai máy.

Mặc định đo bốn cặp W0/W1 (20/16, 20/64, 80/16, 80/64), với 4, 8 và 16 client, mỗi mức ba lượt cho mỗi pipeline. Cả bốn cặp áp dụng cùng 80 giao dịch ban đầu và 64 giao dịch tiếp theo. Thuật toán xem W0 giao dịch cuối của đoạn đầu và W1 giao dịch cuối của đoạn sau. Cùng 119 giao dịch kế tiếp được dùng để đếm tỷ lệ liên máy. Các cặp cùng W0 dùng lại TN1. BenchBase sinh giao dịch mới cho 72 lượt đo tốc độ.

Xem `src/result/tpcc_matrix/run.log` và `report.md` (cập nhật sau từng cặp). Dùng thư mục khác cho đợt mới, ví dụ:

```bash
TPCC_MATRIX_DIR=src/result/tpcc_other bash src/scripts/run_experiments.sh background --pairs 20:16 40:32 --clients 4 8 --test-count 150
```

## Chạy riêng từng bước

TN1 phát lại cùng giao dịch BenchBase trên hai cách chia ban đầu. TN2 áp dụng cùng bước tối ưu cho cả hai cách chia rồi dùng BenchBase sinh giao dịch mới qua gateway PostgreSQL. [Phương pháp và kết quả đợt đầu](tpcc-partitioning-experiment.md)

Các module đo TPC-C nằm trong [src/experiments](../src/experiments) và dùng thuật toán từ `src/newsql` và `src/BPG`. `prepare_benchbase_tn1`, `place_initial_tpcc` và `replay_benchbase` chuẩn bị, triển khai và kiểm tra dữ liệu TN1. `optimize_benchbase` dùng dấu vết giao dịch từ bước phát lại để tạo phương án TN2. Script [benchbase_tn2.sh](../src/scripts/benchbase_tn2.sh) triển khai từng phương án với lệnh `prepare`, phát lại để kiểm tra site với `trace` và đo hiệu năng với `bench-all`.

Khi đã có snapshot TN2 tạo bằng phiên bản này và các tệp đối chiếu trong thư mục kết quả, có thể chuẩn bị các bản sao và chạy các lượt bấm giờ trên cụm thử nghiệm. Dùng `TPCC_RESULTS_DIR` để trỏ tới thư mục của lần đo.

```bash
export TPCC_RESULTS_DIR=src/result/tpcc_experiments
bash src/scripts/benchbase_commit_samples.sh "$TPCC_RESULTS_DIR/benchbase-commits.jar"
bash src/scripts/benchbase_tn2.sh bench-prepare-all
bash src/scripts/benchbase_tn2.sh bench-all
```

Script dùng `CRDB_LOCAL_IP` trong `.env` để kết nối CockroachDB và container `ddbm-postgres-1` làm gateway. Tệp tổng hợp `tn2-verified-results.json` được tạo sau khi đối chiếu đủ 12 lượt với mẫu commit gốc.
