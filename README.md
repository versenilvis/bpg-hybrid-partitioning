# BPG Hybrid Partitioning

## Giới thiệu

Đồ án so sánh BPG và Algorithm 5 của NewSQL ở bước phân chia dữ liệu ban đầu. Cả hai phương án cùng dùng bước tối ưu của NewSQL. Nhóm dùng TPC-C để đo độ trễ và tỷ lệ giao dịch cần truy cập cả hai máy.

> [!IMPORTANT]
> Bộ thực nghiệm hiện chỉ hỗ trợ **đúng 2 máy**, mỗi máy chạy một node CockroachDB. Chưa hỗ trợ cụm từ 3 máy trở lên.

## 1. Chọn cấu hình của bạn

**Máy A** chạy site 1, bộ đo và lưu kết quả. **Máy B** chạy site 2. Cài Docker và Tailscale trên cả hai máy. Trên Windows, dùng PowerShell 7 và Docker Desktop ở chế độ Linux containers. Không cần cài Ubuntu, Python hoặc Java riêng.

| Nếu bạn dùng | Máy A | Máy B |
|---|---|---|
| 2 máy Windows | Windows | Windows |
| 1 máy Windows và 1 máy Linux | Linux | Windows |
| 2 máy Linux (khuyến nghị) | Linux | Linux hoặc VPS Linux |

<a id="cluster"></a>

## 2. Dựng cụm CockroachDB

- **A chạy Windows** - [Khởi tạo A, cho B tham gia và kiểm tra hai node](docs/windows.md).
- **A chạy Linux** - [Khởi tạo A và chọn lệnh cho B theo hệ điều hành](docs/linux.md).

Chỉ tiếp tục khi cả hai node báo `YES`. Đường chạy Windows còn cần kiểm chứng trên hai máy thật.

## 3. Chuẩn bị bộ đo trên máy A

Từ thư mục gốc của dự án, làm theo [hướng dẫn kết nối bộ đo Docker với site 1 và nạp dữ liệu](docs/docker-runner.md). Máy B chỉ cần giữ node hoạt động.

<a id="run"></a>

## 4. Chạy TN1 và TN2 trên máy A

Dùng cùng hai lệnh sau trong PowerShell hoặc Bash. Lệnh đầu in kế hoạch, lệnh sau chạy cả hai thí nghiệm.

```sh
docker compose -f compose.tpcc.yml run --rm runner plan
docker compose -f compose.tpcc.yml run --rm runner run
```

Giữ hai máy hoạt động đến khi hoàn tất. [Xem tiến độ và chạy tiếp khi bị ngắt](docs/docker-runner.md#status). Báo cáo nằm ở `src/result/docker/tpcc_matrix/report.md`.

## Thành viên

- [@versenilvis](https://github.com/versenilvis)
- [@ChuongLe279](https://github.com/ChuongLe279)
