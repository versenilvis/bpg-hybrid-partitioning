# BPG Hybrid Partitioning

## Giới thiệu

Đồ án so sánh BPG và Algorithm 5 của NewSQL ở bước phân chia dữ liệu ban đầu. Cả hai phương án cùng dùng bước tối ưu của NewSQL. Nhóm dùng TPC-C để đo độ trễ và tỷ lệ giao dịch cần truy cập cả hai máy.

## Cài đặt

Dùng Python 3.10 trở lên. Chạy các lệnh sau từ thư mục gốc để cài đặt và xem kế hoạch thực nghiệm mà chưa cần kết nối cơ sở dữ liệu.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m src.experiments.run_matrix --plan
```

[PowerShell trên Windows](docs/windows.md) · [Docker trên hai máy](docs/docker-two-hosts.md) · [Chạy thực nghiệm TPC-C](docs/run-tpcc.md)

> [!IMPORTANT]
> Để đảm bảo tính chính xác và cũng như ít xảy ra lỗi trong quá trình chạy thực nghiệm, hãy dùng toàn bộ môi trường là Linux

## Thành viên

- [@versenilvis](https://github.com/versenilvis)
- [@ChuongLe279](https://github.com/ChuongLe279)
