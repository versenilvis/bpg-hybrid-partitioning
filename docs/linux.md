# Dựng cụm CockroachDB với máy A chạy Linux

Máy A chạy CockroachDB site 1, PostgreSQL, BenchBase và script đo. Dùng Bash trên Linux hoặc trong máy ảo Ubuntu. Máy B chạy site 2 trên Linux, VPS Linux hoặc Windows. Không cần SSH giữa hai máy.

Nếu đã có cụm, nhập IP theo bước 1, bỏ qua phần tạo node và chỉ chạy truy vấn SELECT ở bước 2. Dùng lại snapshot nếu có.

## 1. Chuẩn bị cả hai máy

Trên B dùng Windows, [chuẩn bị PowerShell, Docker Desktop và Tailscale](windows.md#prepare). Chưa chạy `up` cho đến khi máy A khởi tạo xong.

Cài [Docker Engine và Compose](https://docs.docker.com/engine/install/ubuntu/) cùng [Tailscale](https://tailscale.com/download/linux) trong từng hệ điều hành Linux. Dùng tài khoản chạy được Docker. Kết nối hai máy vào cùng mạng Tailscale và lấy IP bằng `tailscale ip -4` trên từng máy.

**Chỉ dùng dữ liệu giả trong mạng thử nghiệm riêng.** [CockroachDB chạy với `--insecure`](https://www.cockroachlabs.com/docs/stable/cockroach-start) cho phép người kết nối toàn quyền truy cập. Giới hạn TCP 26257 trong chính sách Tailscale cho đúng hai máy, không mở cổng ra Internet. Dùng máy thử nghiệm chưa có container hoặc volume trùng tên. Cấu hình một bản sao không chịu được mất node.

Dán khối lệnh sau vào Bash trên **A** và chỉ lặp lại trên **B nếu B chạy Linux**. Nhập IP của A trước, IP của B sau. Giữ cửa sổ Bash mở để dùng lại biến và hàm `start_site`.

```bash
read -rp 'IP Tailscale máy A > ' A
read -rp 'IP Tailscale máy B > ' B
docker version
docker pull cockroachdb/cockroach:v26.4.1
start_site() {
  local n="$1" ip="$2"
  [[ -n "$A" && -n "$B" && "$A" != "$B" && "$ip" == "$(tailscale ip -4 | head -1)" ]] || return 1
  docker run -d --name "crdb-site$n" --network host \
    -v "crdb_site$n:/cockroach/cockroach-data" \
    cockroachdb/cockroach:v26.4.1 start --insecure --locality="site=$n" \
    --listen-addr="$ip:26257" --advertise-addr="$ip:26257" \
    --http-addr=127.0.0.1:8080 --join="$A:26257,$B:26257"
}
```

## 2. Khởi tạo theo thứ tự

**Máy A** chạy trước để nhận node 1. Chỉ chạy `init` một lần khi tạo cụm mới. Nếu node chưa sẵn sàng, chờ vài giây rồi thử lại lệnh `init`.

```bash
tailscale ping "$B"
start_site 1 "$A"
docker exec crdb-site1 cockroach init --insecure --host="$A:26257"
```

<a id="site2"></a>

**Máy B** chạy sau khi A khởi tạo thành công. Nếu B dùng Windows, chạy [crdb.ps1 cho site 2](windows.md#site2) rồi quay lại phần kiểm tra cụm. Chỉ chạy khối Bash dưới đây nếu B dùng Linux.

```bash
tailscale ping "$A"
start_site 2 "$B"
```

<a id="verify"></a>

**Máy A** đặt một bản sao cho cụm thử nghiệm mới.

```bash
docker exec crdb-site1 cockroach sql --insecure --host="$A:26257" -e \
  'ALTER RANGE default CONFIGURE ZONE USING num_replicas = 1;'
```

Trên A, kiểm tra node 1 có `site=1`, node 2 có `site=2` và cả hai có `is_live=YES`.

```bash
docker exec crdb-site1 cockroach sql --insecure --host="$A:26257" -e \
  'SELECT node_id, locality_raw, is_live FROM information_schema.crdb_nodes;'
```

Nếu thiếu node, kiểm tra quyền truy cập Tailscale và `docker logs crdb-site2` trên B. Không chạy thêm `crdb.sh up` hoặc `reset` vì các lệnh đó tạo lại container. Sau khi tắt máy, chạy `docker start crdb-site1` trên A và `docker start crdb-site2` trên B nếu IP vẫn giữ nguyên.

<a id="benchbase"></a>

## 3. Chuẩn bị bộ đo trên máy A

[Dùng bộ đo Docker](docker-runner.md) để chạy cùng quy trình với Windows. Giữ cửa sổ Bash có biến `A` và `B` đang mở.

### Tuỳ chọn cũ cho Linux chạy Python trực tiếp

Bỏ qua phần này khi dùng bộ đo Docker.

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

Tiếp tục theo [hướng dẫn chạy bằng Bash](run-tpcc.md) trên A. Giữ cả hai máy hoạt động trong suốt thời gian đo.
