# Kiểm thử gateway với W0=20 và W1=16

Máy chính và VPS chạy CockroachDB, client BenchBase đi qua gateway PostgreSQL. Dữ liệu được khôi phục từ các bản sao đã lưu trước và sau bước chia cột của cùng đợt đo.

## Phát lại 119 giao dịch

Cả hai giai đoạn đếm site do gateway ghi nhận. Kiểm tra từng kết quả SQL bằng mã băm của bản gốc. Số site không phản ánh trực tiếp lưu lượng mạng hoặc lượt đọc chỉ mục.

| Pipeline | Trước chia cột | Sau chia cột | Giao dịch đổi site |
|---|---:|---:|---|
| NewSQL | 111/119 | 112/119 | 56 |
| BPG | 98/119 | 98/119 | Không có |

NewSQL chỉ khác ở giao dịch kiểm tra tồn kho số 56. Trước khi tách cột, CockroachDB loại mặt hàng 40615 có số lượng 96 ngay tại nguồn theo điều kiện dưới 18. Sau khi tách cột, gateway ghi nhận site của dòng này trước khi loại nó. Thử truy vấn riêng sau khi phát lại và lọc ở gateway trên cả hai bản đều cho 15 mặt hàng, ghi nhận cả hai site. Kết quả trong bảng vẫn là số liệu phát lại gốc.

## Chạy giao dịch mới

Một lượt cho mỗi mức tải và pipeline. Cùng seed 901, làm nóng 10 giây, đặt thời gian đo 45 giây. TPS dùng thời gian BenchBase ghi nhận. Số lần thử lại của máy chủ có thể bao gồm cả thời gian làm nóng. Không dùng lượt thử này để xếp hạng p95.

| Client | Pipeline | Commit trong khoảng đo | TPS | Lượt server yêu cầu thử lại | Lỗi SQL ngoài dự kiến |
|---:|---|---:|---:|---:|---:|
| 4 | NewSQL | 16 | 0,348 | 13 | 0 |
| 4 | BPG | 6 | 0,133 | 10 | 0 |
| 8 | NewSQL | 12 | 0,267 | 28 | 0 |
| 8 | BPG | 9 | 0,200 | 23 | 0 |
| 16 | NewSQL | 14 | 0,304 | 81 | 0 |
| 16 | BPG | 17 | 0,378 | 69 | 0 |

Tổng thời gian 33 phút 58 giây, gồm khôi phục, kiểm tra vị trí, phát lại và đo.
