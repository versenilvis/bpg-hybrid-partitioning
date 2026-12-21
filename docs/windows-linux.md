# Windows - Linux · Chạy TN1 và TN2 bằng Docker

| Máy | Hệ điều hành | Công việc |
|---|---|---|
| A · site 1 | Linux | Chạy CockroachDB, PostgreSQL, BenchBase và lưu báo cáo |
| B · site 2 | Windows | Chạy node CockroachDB thứ hai |

Trên Windows, dùng PowerShell 7 và Docker Desktop ở chế độ Linux containers. Không cần cài Ubuntu riêng. Cấu hình này chưa được kiểm thử đầy đủ trên hai máy thật.

## 1. Chuẩn bị hai máy

- **Máy A** cài [Docker Engine và Compose](https://docs.docker.com/engine/install/) và dùng tài khoản chạy được Docker trong Bash.
- **Máy B** cài [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) và [PowerShell 7](https://learn.microsoft.com/powershell/scripting/install/installing-powershell-on-windows). Mở Docker Desktop trước khi chạy lệnh.
- **Cả hai máy** cài [Tailscale](https://tailscale.com/download), đăng nhập cùng mạng và chạy `tailscale ip -4`. Ghi lại IP của A và B. Chạy `docker version` trên mỗi máy và `docker compose version` trên A. Cần Compose v2 trở lên.

> [!WARNING]
> Chỉ dùng dữ liệu giả trên mạng thử nghiệm riêng. CockroachDB chạy với `--insecure`. Giới hạn TCP 26257 cho hai máy trong Tailscale và tường lửa. Không mở cổng ra Internet.

Cài Git và tải dự án trên **cả A và B**. Nếu đã có mã nguồn, mở terminal tại thư mục gốc dự án.

```sh
git clone https://github.com/versenilvis/bpg-hybrid-partitioning.git
cd bpg-hybrid-partitioning
```

Giữ các terminal mở để dùng lại biến ở bước sau. Các bước khởi tạo dưới đây dành cho cụm mới. Nếu đã có cụm hoạt động, bỏ qua bước 2 và 3, kiểm tra hai node ở bước 4 rồi tiếp tục.

Chỉ trên A, nhập IP của A trước rồi đến B. Dán cả khối sau vào Bash để tạo hàm khởi động node.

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

## 2. Máy A · Khởi tạo site 1

Chạy từng lệnh. Đợi node khởi động trước khi chạy `init`. Chỉ khởi tạo một lần cho cụm mới. Nếu node chưa sẵn sàng, chờ vài giây rồi thử lại riêng lệnh `init`.

```bash
tailscale ping "$B"
start_site 1 "$A"
docker exec crdb-site1 cockroach init --insecure --host="$A:26257"
```

## 3. Máy B · Tham gia cụm

Sau khi A báo `Cluster successfully initialized`, chạy trên B bằng PowerShell 7. Nhập IP Tailscale của A.

```powershell
$A = Read-Host 'IP Tailscale máy A'
if (!(Test-NetConnection -ComputerName $A -Port 26257 -InformationLevel Quiet)) {
    throw 'Kiểm tra kết nối Tailscale và cổng 26257 trên máy A.'
}
.\src\scripts\crdb.ps1 -Action up -Site 2 -PeerIP $A
.\src\scripts\crdb.ps1 -Action status -Site 2
```

Giữ B hoạt động. Các bước còn lại chạy trên **máy A**.

## 4. Máy A · Kiểm tra cả hai node

```bash
A="$(tailscale ip -4 | head -1)"
docker exec crdb-site1 cockroach sql --insecure --host="$A:26257" -e \
  'SELECT node_id, locality_raw, is_live FROM information_schema.crdb_nodes;'
```

Chỉ tiếp tục khi node 1 ở `site=1`, node 2 ở `site=2` và cả hai báo `YES`. Nếu thiếu node, đợi vài giây rồi kiểm tra lại. Xem `docker logs --tail 40 crdb-site2` trên B nếu vẫn chưa kết nối được.

Với **cụm thử nghiệm mới**, đặt một bản sao. Cấu hình này không chịu được mất node.

```bash
docker exec crdb-site1 cockroach sql --insecure --host="$A:26257" -e \
  'ALTER RANGE default CONFIGURE ZONE USING num_replicas = 1;'
```

## 5. Máy A · Chuẩn bị bộ đo và dữ liệu

Mở Bash trên máy A (Linux) tại thư mục gốc dự án. Chạy hai lệnh sau để tạo bộ đo và khởi động PostgreSQL. Lần đầu, Docker sẽ tải và biên dịch [BenchBase](https://github.com/cmu-db/benchbase).

```bash
docker compose -f compose.tpcc.yml build runner
docker compose -f compose.tpcc.yml up -d --wait postgres
```

Đặt IP của A và quyền ghi kết quả. Lặp lại khối này khi mở terminal Bash mới.

```bash
export TPCC_SITE1_HOST="$(tailscale ip -4 | head -1)"
export TPCC_USER="$(id -u):$(id -g)"
mkdir -p src/result/docker
```

Kiểm tra kết nối. Kết quả cần có cả hai site ở trạng thái `YES` và database `tpcc_smoke`.

```bash
docker compose -f compose.tpcc.yml run --rm runner check
```

### Nạp dữ liệu TPC-C lần đầu

**Không cần tải bộ dữ liệu riêng.** Nếu cụm đã có bản sao TPC-C hai kho hàng tại `nodelocal://1/tpcc_clean`, chuyển sang bước 6.

Nếu chưa có bản sao, hãy đảm bảo cụm hỗ trợ sao lưu và khôi phục rồi chạy lệnh sau trên máy A. Nếu cơ sở dữ liệu `tpcc` đã tồn tại, lệnh sẽ dừng để tránh ghi đè.

```bash
docker compose -f compose.tpcc.yml run --rm runner load
```

BenchBase tự sinh dữ liệu cho hai kho hàng và nạp vào CockroachDB. Script kiểm tra 9 bảng rồi lưu bản sao tại `nodelocal://1/tpcc_clean` để dùng lại cho các lần đo sau.

## 6. Máy A · Chạy thực nghiệm

Xem kế hoạch trước khi chạy.

```bash
docker compose -f compose.tpcc.yml run --rm runner plan
```

**Chạy thử 6 lượt (tuỳ chọn)** với 4 client và 12 giao dịch kiểm thử. Kết quả nằm riêng trong `src/result/docker/pilot/`.

```bash
docker compose -f compose.tpcc.yml run --rm -e TPCC_MATRIX_DIR=src/result/pilot runner run --pairs 20:16 --clients 4 --test-count 12
```

**Chạy đủ 72 lượt** sau khi chạy thử xong hoặc bỏ qua lần thử. TN1 đo ngay sau khi phân chia. TN2 đo lại sau tối ưu. Giữ cả hai máy thức và không đóng terminal đang chạy.

```bash
docker compose -f compose.tpcc.yml run --rm runner run
```

## 7. Máy A · Xem tiến độ và báo cáo

Mở terminal thứ hai tại thư mục gốc dự án. Đặt lại hai biến `TPCC_SITE1_HOST` và `TPCC_USER` như bước 5.

```bash
docker compose -f compose.tpcc.yml run --rm --no-deps runner status
```

Nếu đang chạy thử, thêm `-e TPCC_MATRIX_DIR=src/result/pilot` trước `runner status`.

- Báo cáo chính nằm tại `src/result/docker/tpcc_matrix/report.md`, có tổng thời gian sau khi hoàn tất.
- Nhật ký nằm tại `src/result/docker/tpcc_matrix/run.log`. Thư mục kết quả có thể chứa thông tin kết nối, tránh chia sẻ toàn bộ thư mục.
- Nếu bị ngắt, giữ nguyên cụm, gateway và thư mục kết quả rồi chạy lại đúng lệnh ở bước 6. Không chạy lại `init`, `load` hoặc `down -v`.

## Dừng và mở lại cụm

Khi đã đo xong, trên A chạy `docker compose -f compose.tpcc.yml stop postgres`. Trên A, chạy `docker stop crdb-site1`. Trên B, chạy `.\src\scripts\crdb.ps1 -Action stop -Site 2`.

Khi IP hai máy vẫn giữ nguyên, chạy `docker start crdb-site1` trên A và `docker start crdb-site2` trên B. Trên A, mở lại PostgreSQL bằng lệnh `up` ở bước 5 và kiểm tra kết nối bằng `check`.
