# Chạy TN1 và TN2 trong Docker

Chạy tất cả lệnh ở đây trên **máy A**, từ thư mục gốc dự án. Giữ máy B hoạt động. Dùng PowerShell 7 trên Windows hoặc Bash trên Linux. Cần Docker Compose v2 trở lên và [cụm hai site đã khởi tạo](../README.md#cluster).

## 1. Tạo bộ đo và gateway

```sh
docker compose -f compose.tpcc.yml build runner
docker compose -f compose.tpcc.yml up -d --wait postgres
```

Lần build đầu tải và biên dịch BenchBase. Docker image chứa Python, Bash, Java, công cụ PostgreSQL và hai bản BenchBase. Bản gốc thu giao dịch. Bản đã chỉnh sửa nạp dữ liệu và đo giao dịch thành công qua gateway. Không cần chia sẻ Docker socket với bộ đo.

## 2. Kết nối site 1

Chọn **một** cách theo hệ điều hành máy A.

### Windows dùng crdb.ps1

Gắn container site 1 vào mạng của bộ đo một lần. Cả bộ đo và PostgreSQL sẽ tìm thấy site 1 bằng tên `crdb-site1`.

```powershell
docker network connect bpg-lab_default crdb-site1
```

Nếu Docker báo đã có kết nối, tiếp tục bước 3. Khi chỉ muốn dừng gateway, dùng `docker compose -f compose.tpcc.yml stop postgres` để giữ mạng. Mở lại bằng lệnh `up` ở bước 1.

### Linux dùng mạng host

Trong cùng cửa sổ Bash, đặt địa chỉ Tailscale của A và tạo thư mục kết quả cho tài khoản hiện tại. Khi mở terminal mới, đặt lại hai biến môi trường.

```bash
export TPCC_SITE1_HOST="$(tailscale ip -4 | head -1)"
export TPCC_USER="$(id -u):$(id -g)"
mkdir -p src/result/docker
```

## 3. Kiểm tra và nạp dữ liệu

```sh
docker compose -f compose.tpcc.yml run --rm runner check
```

Cần thấy `1|site=1|YES`, `2|site=2|YES` và `tpcc_smoke`. Nếu thiếu node, kiểm tra kết nối giữa hai máy. Nếu tên `crdb-site1` không phân giải được, kiểm tra lại bước 2.

Chỉ chạy lệnh sau trên **cụm thử nghiệm mới** có quyền sao lưu và khôi phục. Nếu đã có snapshot TPC-C hai warehouse tại `nodelocal://1/tpcc_clean`, bỏ qua lệnh này.

```sh
docker compose -f compose.tpcc.yml run --rm runner load
```

Lệnh tạo database `tpcc`, nạp dữ liệu, kiểm tra số dòng của 9 bảng rồi tạo snapshot. Nếu database đã tồn tại, lệnh dừng để giữ dữ liệu cũ. Nếu lần nạp trước bị ngắt, kiểm tra dữ liệu và snapshot trước khi quyết định tạo cụm thử nghiệm khác.

## 4. Chạy và xem kết quả

```sh
docker compose -f compose.tpcc.yml run --rm runner plan
docker compose -f compose.tpcc.yml run --rm runner run
```

Mặc định có 72 lượt đo. Giữ cửa sổ lệnh mở và tắt chế độ ngủ của cả hai máy. TN1 so sánh hai cách chia ban đầu. TN2 dùng cùng bước tối ưu cho hai phương án rồi đo lại. Cả hai đếm site qua cùng gateway PostgreSQL.

### Chạy thử trước khi đo đủ 72 lượt

Lệnh sau chạy một cấu hình với 4 client, 12 giao dịch kiểm thử và 3 lượt cho mỗi phương án. Kết quả lưu riêng trong `src/result/docker/pilot/`. Chỉ dùng để kiểm tra quy trình. Không chạy cùng lúc với đợt đo chính.

```sh
docker compose -f compose.tpcc.yml run --rm -e TPCC_MATRIX_DIR=src/result/pilot runner run --pairs 20:16 --clients 4 --test-count 12
```

<a id="status"></a>

### Xem tiến độ và chạy tiếp

Mở terminal thứ hai trong cùng thư mục dự án.

```sh
docker compose -f compose.tpcc.yml run --rm --no-deps runner status
```

Nếu đang chạy thử, thêm `-e TPCC_MATRIX_DIR=src/result/pilot` trước `runner status`.

Kết quả mặc định trên máy A nằm trong `src/result/docker/tpcc_matrix/`. Tệp `run.log` lưu tiến độ và `report.md` được cập nhật sau mỗi cặp cấu hình. Khi chạy xong, báo cáo có tổng thời gian. Thư mục này có thể chứa log SQL và cấu hình kết nối, không chia sẻ nguyên thư mục.

Khi bị ngắt, giữ nguyên cụm, gateway, thư mục kết quả và cấu hình. Chạy lại lệnh `run` để tiếp tục từ bước đã lưu. Không dùng `down -v` vì sẽ xoá dữ liệu gateway. Để đo lại từ đầu, dùng cụm thử nghiệm riêng và thư mục kết quả trống.
