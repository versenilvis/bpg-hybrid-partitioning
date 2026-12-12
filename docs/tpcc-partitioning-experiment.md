# Thực nghiệm phân vùng TPC-C trên hai máy

Cả hai pipeline chạy trên cùng dữ liệu TPC-C có hai warehouse. Site 1 là máy chính, site 2 là VPS. Hai máy chạy CockroachDB v26.4.1 và kết nối qua Tailscale, với RTT trung bình khoảng 50 ms. [Thiết kế thực nghiệm](https://github.com/versenilvis/bpg-hybrid-partitioning/issues/9)

## Luồng dữ liệu và giao dịch

1. BenchBase sinh 20 giao dịch để dựng cách chia ban đầu. **BPG thay thế** dùng BPG để gán các mảnh ngang vào hai site. **Thuần NewSQL** dùng Algorithm 5. Mỗi site giữ các phần dữ liệu được gán cho nó.
2. **TN1** đo ngay sau khi chia. Sau đó cả hai pipeline dùng chung 16 giao dịch riêng và Algorithms 2–4 của NewSQL để quyết định cột nào giữ nguyên, chuyển máy hoặc sao chép.
3. Trong phần đo hiệu năng **TN2**, các client BenchBase sinh giao dịch TPC-C mới theo cùng cấu hình và cùng seed ở mỗi cặp lượt. Chúng gửi SQL đến gateway PostgreSQL. Gateway tìm dữ liệu trên hai site CockroachDB, ghép các cột khi đọc và cập nhật các bản sao khi ghi.

Ví dụ, một giao dịch thanh toán có thể cần cập nhật warehouse ở máy chính và khách hàng ở VPS. BenchBase gửi giao dịch như bình thường, còn vị trí dữ liệu quyết định gateway phải truy cập một hay hai máy.

## TN1 · Đo sau khi chia ban đầu

Phát lại cùng 119 giao dịch kiểm thử riêng trên hai cách chia. Đọc dấu vết truy cập của CockroachDB để xác định từng giao dịch chạm dữ liệu ở site nào. Một giao dịch chạm cả hai site được tính một lần. Kết quả SQL khớp ở cả 119 giao dịch.

| Pipeline | Giao dịch liên máy | Tỷ lệ |
|---|---:|---:|
| Thuần NewSQL | 111/119 | 93,28% |
| BPG thay thế | 109/119 | 91,60% |

## TN2 · Đo sau khi tối ưu

Triển khai lần lượt hai phương án sau tối ưu. Phát lại cùng 119 giao dịch để đếm giao dịch liên máy theo site mà gateway truy cập. Kết quả SQL khớp với TN1 ở cả 119 giao dịch.

Để đo hiệu năng, cho BenchBase chạy giao dịch mới ở mức **4 và 16 client**, mỗi cấu hình 3 lượt trên các bản sao mới. Mỗi lượt làm nóng 10 giây rồi đo khoảng 45 giây. TPS là số giao dịch commit mỗi giây. p95 là mốc thời gian mà ít nhất 95% giao dịch đã commit hoàn thành, tính cả thời gian thử lại. Bảng dùng trung vị của 3 lượt cho TPS và p95.

| Pipeline | Giao dịch liên máy | TPS · 4 client | p95 · 4 client (ms) | TPS · 16 client | p95 · 16 client (ms) |
|---|---:|---:|---:|---:|---:|
| Thuần NewSQL | 115/119 (96,64%) | 0,644 | 11.632,09 | 0,804 | 14.908,60 |
| BPG thay thế | 109/119 (91,60%) | 0,467 | 13.866,51 | 0,133 | 19.044,68 |

## Chú ý

- Ở TN1, Thuần NewSQL gán trực tiếp 448 dòng từ log ban đầu. Các dòng còn lại được chia theo khóa warehouse hoặc mã mặt hàng.
- TN1 đếm site từ dấu vết CockroachDB, còn TN2 đếm theo định tuyến của gateway. Ưu tiên so sánh hai pipeline trong cùng một thí nghiệm.
- Ở mức 16 client, BPG chỉ có 5–8 giao dịch commit mỗi lượt. Với số mẫu đó, p95 là độ trễ của giao dịch chậm nhất trong lượt. Độ trễ TN2 bao gồm thời gian qua gateway.

## Kết luận

BPG có ít giao dịch liên máy hơn trong cả hai thí nghiệm. Sau tối ưu, Thuần NewSQL đạt TPS cao hơn và p95 thấp hơn ở cả hai mức tải đã đo.
