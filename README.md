# BPG Hybrid Partitioning

## Giới thiệu

Đồ án so sánh BPG và Algorithm 5 của NewSQL ở bước phân chia dữ liệu ban đầu. Cả hai phương án cùng dùng bước tối ưu của NewSQL. Nhóm dùng TPC-C để đo độ trễ và tỷ lệ giao dịch cần truy cập cả hai máy.

> [!IMPORTANT]
> Bộ thực nghiệm hiện chỉ hỗ trợ **đúng 2 máy**, mỗi máy chạy một node CockroachDB. Chưa hỗ trợ cụm từ 3 máy trở lên.

## Cài đặt và chạy thực nghiệm

Chọn hướng dẫn phù hợp với hai máy của bạn. Mỗi hướng dẫn đi từ cài đặt Docker đến chạy TN1, TN2 và xem báo cáo.

| Hướng dẫn | Máy A · chạy bộ đo | Máy B · site 2 |
|---|---|---|
| [Windows - Windows](docs/windows-windows.md) | Windows | Windows |
| [Windows - Linux](docs/windows-linux.md) | Linux | Windows |
| [Linux - Linux](docs/linux-linux.md) **(khuyến nghị)** | Linux | Linux hoặc VPS Linux |

> Trên Windows, dùng PowerShell 7 và Docker Desktop.

## Dữ liệu TPC-C

**Không cần tải bộ dữ liệu riêng.** Ở bước 5 của mỗi hướng dẫn, Docker tải và biên dịch [BenchBase](https://github.com/cmu-db/benchbase). Sau khi kiểm tra kết nối, chạy lệnh sau trên máy A nếu cụm chưa có bản sao TPC-C hai kho hàng.

```bash
docker compose -f compose.tpcc.yml run --rm runner load
```

BenchBase tự sinh dữ liệu cho hai kho hàng và nạp vào CockroachDB. Script lưu bản sao tại `nodelocal://1/tpcc_clean` để dùng lại cho các lần đo sau.

## Thành viên

- [@versenilvis](https://github.com/versenilvis)
- [@ChuongLe279](https://github.com/ChuongLe279)
