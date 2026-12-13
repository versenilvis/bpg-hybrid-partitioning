# TPC-C trên hai site với nhiều cấu hình

Hai pipeline dùng chung 263 giao dịch BenchBase. Từ 80 giao dịch đầu, mỗi pipeline dùng W0 giao dịch cuối để chia dữ liệu. Từ 64 giao dịch tiếp theo, dùng W1 giao dịch cuối để tối ưu. Phát lại 119 giao dịch còn lại để đếm site. Kết quả SQL khớp giữa các phương án. Các cấu hình cùng W0 dùng chung TN1.

Để đo hiệu năng, BenchBase sinh giao dịch mới qua gateway PostgreSQL nối với hai site CockroachDB trên máy chính và VPS. Mỗi mức tải chạy 3 lượt, mỗi lượt làm nóng 10 giây và đo khoảng 45 giây. Bảng ghi trung vị của 3 lượt. Tổng cộng 4 cấu hình × 2 pipeline × 3 mức tải × 3 lượt = 72 lượt.

## Giao dịch liên máy (%)

TN1 đếm site chứa dữ liệu qua dấu vết KV của CockroachDB. TN2 đếm site do gateway ghi nhận. Chỉ so sánh hai pipeline trong cùng một giai đoạn.

| W0 | W1 | TN1 NewSQL | TN1 BPG | TN2 NewSQL | TN2 BPG |
|---:|---:|---:|---:|---:|---:|
| 20 | 16 | 94.12 | 82.35 | 96.64 | 89.92 |
| 20 | 64 | 94.12 | 82.35 | 96.64 | 92.44 |
| 80 | 16 | 94.12 | 89.92 | 96.64 | 93.28 |
| 80 | 64 | 94.12 | 89.92 | 96.64 | 93.28 |

## Hiệu năng sau tối ưu

| W0 | W1 | Client | p95 NewSQL (s) | p95 BPG (s) | TPS NewSQL | TPS BPG |
|---:|---:|---:|---:|---:|---:|---:|
| 20 | 16 | 4 | 6.49 | 14.82 | 1.200 | 0.435 |
| 20 | 16 | 8 | 7.65 | 20.32 | 1.044 | 0.478 |
| 20 | 16 | 16 | 18.61 | 17.41 | 0.630 | 0.304 |
| 20 | 64 | 4 | 19.58 | 8.95 | 0.267 | 0.178 |
| 20 | 64 | 8 | 21.68 | 16.13 | 0.196 | 0.087 |
| 20 | 64 | 16 | 10.64 | 10.34 | 0.130 | 0.044 |
| 80 | 16 | 4 | 25.18 | 10.80 | 0.422 | 0.444 |
| 80 | 16 | 8 | 17.10 | 11.56 | 0.478 | 0.400 |
| 80 | 16 | 16 | 19.82 | 16.86 | 0.422 | 0.156 |
| 80 | 64 | 4 | 21.98 | 11.86 | 0.283 | 0.267 |
| 80 | 64 | 8 | 22.42 | 16.84 | 0.267 | 0.261 |
| 80 | 64 | 16 | 17.05 | 7.07 | 0.067 | 0.043 |

## Vì sao tỷ lệ liên máy có thể tăng?

- **NewSQL** tăng từ 112 lên 115 giao dịch trong cả bốn cấu hình. Ba giao dịch Delivery số 55, 82 và 107 chuyển từ một site sang hai site. Trong thử nghiệm nhỏ dùng cùng mã gateway với hai đơn hàng ở hai site và chưa tách cột, truy vấn lấy đơn cũ nhất của giao dịch 55 ghi nhận cả hai site trước khi trả về một đơn. Cách đếm này có thể làm số site tăng ngay cả khi cách chia giữ nguyên.
- **BPG** tăng lần lượt 9, 12, 4 và 4 giao dịch. Ở W0=20, W1=16, cả 9 đều là Payment. Với kho 1, doanh thu nằm ở máy 1 và thuế nằm ở máy 2. Gateway ghép dòng và kiểm tra các mảnh khi cập nhật. Thử riêng lệnh cập nhật doanh thu của giao dịch 7 cho thấy gateway ghi nhận cả máy 2 dù lệnh không sửa thuế.
- Không có giao dịch nào chuyển từ hai site về một site trong các dấu vết đã lưu. Các ví dụ trên tái hiện cơ chế bằng PostgreSQL cục bộ. Log cũ chỉ ghi tập site của mỗi giao dịch, không đủ để xác định nguyên nhân cho từng câu SQL trên cụm thật. Muốn đo riêng tác động của chia cột, cần phát lại cùng 119 giao dịch qua cùng gateway trên bản sao trước và sau khi chia cột.

### Kiểm tra mục tiêu trên W1

Trọng số lát cắt là tổng số lần các cặp cột thuộc hai dòng khác nhau được truy cập cùng nhau nhưng không có site chung. Một giao dịch có thể đóng góp nhiều cặp. Thuật toán cũng cần cân bằng tải. Bản chạy giới hạn 2 vòng, 64 bước mỗi vòng, tìm trong phạm vi một cạnh.

| W0 | W1 | NewSQL trước → sau | BPG trước → sau |
|---:|---:|---:|---:|
| 20 | 16 | 29.921 → 19.946 | 53.748 → 47.849 |
| 20 | 64 | 137.006 → 116.543 | 134.320 → 140.627 |
| 80 | 16 | 33.610 → 28.379 | 66.901 → 60.736 |
| 80 | 64 | 143.873 → 132.837 | 266.151 → 260.205 |

Trọng số giảm ở 7/8 trường hợp. Với BPG 20/64, tải hai site chuyển từ 2.423 và 6.023 thành 2.849 và 5.597. Chênh lệch giảm nhưng vẫn vượt ngưỡng ±20% quanh trung bình. Không thể coi mọi phương án trả về đều đạt mục tiêu.

Kiểm tra lại từ thư mục kết quả đã lưu, không cần khởi động cụm.

```bash
python -B -m src.experiments.audit_partitioning src/result/tpcc_matrix/w*_*
```

## Lưu ý khi đọc kết quả

Ở W0=80, W1=64 với 16 client, ba lượt NewSQL chỉ có 4, 3 và 2 mẫu giao dịch thành công. Lượt cuối của BPG có 3 mẫu. Với ít mẫu như vậy, p95 có thể chính là giao dịch chậm nhất trong lượt.

Script cũ đã chạy lại các lượt NewSQL ghi nhận 0 mẫu ở W0=20, W1=64 (8 client, lượt 3, một lần) và W0=80, W1=64 (16 client, lượt 3, ba lần). Bảng trên giữ kết quả chạy lại. Việc loại các lần 0 mẫu có thể khiến TPS của NewSQL trông cao hơn thực tế.

## Kết luận

BPG ghi nhận ít giao dịch liên máy hơn trong từng giai đoạn. NewSQL đạt TPS cao hơn ở 11/12 cấu hình. Chưa đủ bằng chứng để kết luận riêng bước tối ưu làm tăng tỷ lệ giao dịch liên máy.

Tổng thời gian 14 giờ 28 phút 26 giây, gồm cả lúc gián đoạn.
