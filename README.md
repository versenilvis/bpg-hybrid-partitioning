# BPG Hybrid Partitioning

## Giới thiệu

Đồ án so sánh BPG và Algorithm 5 của NewSQL ở bước phân chia dữ liệu ban đầu. Cả hai phương án cùng dùng bước tối ưu của NewSQL. Nhóm dùng TPC-C để đo độ trễ và tỷ lệ giao dịch cần truy cập cả hai máy.

> [!IMPORTANT]
> Bộ thực nghiệm hiện chỉ hỗ trợ **đúng 2 máy**, mỗi máy chạy một node CockroachDB. Chưa hỗ trợ cụm từ 3 máy trở lên.

## 1. Chọn cấu hình của bạn

Máy A chạy thực nghiệm và lưu kết quả. Máy B chạy node thứ hai. Chọn một trường hợp bên dưới rồi chuyển sang bước 2.

### Nếu bạn dùng 2 máy Windows

- **Máy A (site 1)** chạy bộ đo trong [máy ảo Ubuntu](docs/docker-two-hosts.md).
- **Máy B (site 2)** chạy [crdb.ps1](src/scripts/crdb.ps1) trực tiếp bằng PowerShell 7 với Docker Desktop và Tailscale. Không cần cài Ubuntu trên B.

### Nếu bạn dùng 1 máy Windows và 1 máy Linux

- **Máy A (site 1)** là máy Linux, chạy bộ đo bằng Bash.
- **Máy B (site 2)** là máy Windows, chạy [crdb.ps1](src/scripts/crdb.ps1) bằng PowerShell 7 với Docker Desktop và Tailscale. Không cần cài Ubuntu trên B.

### Nếu bạn dùng 2 máy Linux (khuyến nghị)

Chọn máy chính làm A và máy Linux còn lại hoặc VPS Linux làm B. Chạy lệnh trực tiếp trên cả hai máy.

<a id="cluster"></a>

## 2. Kết nối hai máy và dựng cụm

1. [Chuẩn bị mạng và khởi tạo site 1 trên A](docs/linux.md). Nếu A dùng máy ảo, lấy IP Tailscale bên trong Ubuntu.
2. Khi A báo `Cluster successfully initialized`, khởi động site 2 theo [hướng dẫn PowerShell cho B dùng Windows](docs/windows.md#site2) hoặc [hướng dẫn Bash cho B dùng Linux](docs/linux.md#site2).
3. Quay lại A để [cấu hình và kiểm tra cụm](docs/linux.md#verify). Chỉ tiếp tục khi cả hai node đều báo `is_live=YES`.

Cấu hình site 2 trên Windows chưa được kiểm thử đầy đủ trên hai máy thật.

## 3. Chuẩn bị dữ liệu trên máy A

Giữ máy B hoạt động. Trên A, [cài Python, PostgreSQL và BenchBase](docs/linux.md#benchbase), cấu hình `.env` rồi kiểm tra kế hoạch chạy. Nạp dữ liệu TPC-C nếu chưa có bản sao `tpcc_clean`. Lệnh `load` sẽ xoá dữ liệu và bản sao cũ.

<a id="run"></a>

## 4. Chạy TN1 và TN2 trên máy A

Từ thư mục gốc dự án, giữ môi trường Python đã kích hoạt và chạy lần lượt hai lệnh sau. Lệnh đầu in kế hoạch, lệnh sau chạy cả hai thí nghiệm.

```bash
bash src/scripts/run_experiments.sh --plan
bash src/scripts/run_experiments.sh
```

Giữ cả hai máy hoạt động đến khi hoàn tất. Kết quả mặc định nằm trong `src/result/tpcc_matrix/report.md`. Xem [cách chạy nền, kiểm tra tiến độ và tiếp tục khi bị ngắt](docs/run-tpcc.md).

## Thành viên

- [@versenilvis](https://github.com/versenilvis)
- [@ChuongLe279](https://github.com/ChuongLe279)
