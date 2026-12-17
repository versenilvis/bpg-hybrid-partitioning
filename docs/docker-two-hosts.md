# Chạy Docker trên hai máy có Windows

**Dùng PowerShell trực tiếp trên Windows** theo [hướng dẫn dựng cụm](windows.md). Với Windows–Linux, đặt máy Linux làm site 1 để chạy BenchBase. Với hai máy Windows, nếu cần đo cả TN1 và TN2, dùng máy ảo Ubuntu như bên dưới.

| Hai máy vật lý | Máy A · site 1, chạy thực nghiệm | Máy B · site 2 |
|---|---|---|
| Windows và Windows | Ubuntu trong máy ảo | Ubuntu trong máy ảo |
| Windows và Linux | Linux trực tiếp | Ubuntu trong máy ảo trên Windows |

Trên mỗi máy Windows, tạo một máy ảo Ubuntu 24.04 bằng [Hyper-V](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/get-started/create-a-virtual-machine-in-hyper-v) hoặc VirtualBox, bật mạng có Internet. Chạy các lệnh bên dưới bằng Bash trong Linux. Máy A cần truy cập trực tiếp IP của container PostgreSQL và dùng mạng host. [Docker Desktop trên Windows](https://docs.docker.com/desktop/features/networking/networking-how-tos/) có giới hạn truy cập IP riêng của container Linux.

Các lệnh khởi tạo cụm đã được thử với hai container Linux trên cùng một máy. Chưa kiểm thử toàn bộ quy trình qua hai máy Windows.

## 1. Chuẩn bị cả hai máy

Cài [Docker Engine và Compose](https://docs.docker.com/engine/install/ubuntu/) cùng [Tailscale](https://tailscale.com/download/linux) trong từng hệ điều hành Linux. Dùng tài khoản chạy được Docker. Kết nối hai máy vào cùng mạng Tailscale và lấy IP bằng `tailscale ip -4` bên trong Linux.

**Chỉ dùng dữ liệu giả trong mạng thử nghiệm riêng.** [CockroachDB chạy với `--insecure`](https://www.cockroachlabs.com/docs/stable/cockroach-start) cho phép người kết nối toàn quyền truy cập. Giới hạn TCP 26257 trong chính sách Tailscale cho đúng hai máy, không mở cổng ra Internet. Dùng máy thử nghiệm chưa có container hoặc volume trùng tên. Cấu hình một bản sao không chịu được mất node.

Trên cả hai máy, nhập cùng hai địa chỉ, giữ cửa sổ Bash này mở trong các bước sau.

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

**Máy B** chạy sau khi A khởi tạo thành công.

```bash
tailscale ping "$A"
start_site 2 "$B"
```

**Máy A** kiểm tra node 1 có `site=1`, node 2 có `site=2` và cả hai có `is_live=YES`.

```bash
docker exec crdb-site1 cockroach sql --insecure --host="$A:26257" -e \
  'ALTER RANGE default CONFIGURE ZONE USING num_replicas = 1;
   SELECT node_id, locality_raw, is_live FROM information_schema.crdb_nodes;'
```

Nếu thiếu node, kiểm tra quyền truy cập Tailscale và `docker logs crdb-site2` trên B. Không chạy thêm `crdb.sh up` hoặc `reset` vì các lệnh đó tạo lại container. Sau khi tắt máy, chạy `docker start crdb-site1` trên A và `docker start crdb-site2` trên B nếu IP vẫn giữ nguyên.

## 3. Chuẩn bị BenchBase trên máy A

Cài Git, Python 3.10 trở lên, `python3-venv`, `postgresql-client` và `util-linux`. Tại thư mục gốc của bản clone mới, làm theo [phần cài đặt](../README.md#cài-đặt) và giữ môi trường Python đang hoạt động.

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

Tiếp tục theo [hướng dẫn thực nghiệm](run-tpcc.md) trên A. Giữ cả hai máy và máy ảo hoạt động trong suốt thời gian đo.
