# Thực nghiệm phân vùng TPC-C trên hai máy

Cả hai pipeline chạy trên cùng dữ liệu TPC-C có hai warehouse. Site 1 là máy chính, site 2 là VPS. Hai máy chạy CockroachDB v26.4.1 và kết nối qua Tailscale, với RTT trung bình khoảng 50 ms. [Thiết kế thực nghiệm](https://github.com/versenilvis/bpg-hybrid-partitioning/issues/9)

## Luồng dữ liệu và giao dịch

1. BenchBase sinh 20 giao dịch để dựng cách chia ban đầu. **BPG thay thế** dùng BPG để gán các mảnh ngang vào hai site. **Thuần NewSQL** dùng Algorithm 5. Tại bước **Hợp lại** trong sơ đồ, các mảnh được gán cho cùng một máy được nạp vào các bảng của site đó. Máy chính và VPS giữ phần dữ liệu tương ứng.
2. **TN1** đo ngay sau khi chia. Sau đó cả hai pipeline dùng chung 16 giao dịch riêng và Algorithms 2–4 của NewSQL để quyết định cột nào giữ nguyên, chuyển máy hoặc sao chép.
3. Sau khi các mảnh đã được nạp, client mới chạy giao dịch. Ở **TN1**, hệ thống phát lại SQL qua CockroachDB trên dữ liệu vừa chia. Khi đo hiệu năng **TN2**, client BenchBase sinh giao dịch TPC-C mới theo cùng cấu hình và cùng seed ở mỗi cặp lượt, rồi gửi SQL đến gateway PostgreSQL.

**Một giao dịch chạy qua gateway thế nào?** BenchBase vẫn truy vấn các bảng TPC-C quen thuộc. Khi đọc một dòng, gateway dùng khóa của dòng để lấy phần dữ liệu gốc và tra các mảnh cần đọc. Nếu các cột nằm trên hai máy, gateway ghép chúng thành một dòng để trả về cho BenchBase. Khi cập nhật, gateway ghi các cột thay đổi vào đúng nơi lưu và cập nhật mọi bản sao của cột đó.

Ví dụ, nếu dòng khách hàng nằm ở máy chính còn cột số dư đã chuyển sang VPS, gateway lấy phần dòng gốc ở máy chính và số dư ở VPS. Khi giao dịch thanh toán cập nhật số dư, gateway ghi giá trị mới ở VPS và cập nhật bản sao nếu có.

## TN1 · Đo sau khi chia ban đầu

Hai lượt ghi log BenchBase thu được 36 và 99 giao dịch đã commit. Dành 16 giao dịch đầu cho bước tối ưu, còn lại **119 giao dịch kiểm thử**. Cả hai pipeline phát lại cùng 119 giao dịch để so sánh.

Đọc dấu vết truy cập của CockroachDB để xác định từng giao dịch chạm dữ liệu ở site nào. Một giao dịch chạm cả hai site được tính một lần. Kết quả SQL khớp ở cả 119 giao dịch.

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

- 119 là số giao dịch còn lại trong log của đợt này. Chênh lệch 2 giao dịch ở TN1 cần được kiểm tra thêm trên các tập giao dịch lớn hơn.
- Ở TN1, Thuần NewSQL gán trực tiếp 448 dòng từ log ban đầu. Các dòng còn lại được chia theo khóa warehouse hoặc mã mặt hàng.
- TN1 đếm site từ dấu vết CockroachDB, còn TN2 đếm theo định tuyến của gateway. Ưu tiên so sánh hai pipeline trong cùng một thí nghiệm.
- Ở mức 16 client, BPG chỉ có 5–8 giao dịch commit mỗi lượt. Với số mẫu đó, p95 là độ trễ của giao dịch chậm nhất trong lượt. Độ trễ TN2 bao gồm thời gian qua gateway.

## Kết luận

BPG có ít giao dịch liên máy hơn trong cả hai thí nghiệm. Sau tối ưu, Thuần NewSQL đạt TPS cao hơn và p95 thấp hơn ở cả hai mức tải đã đo.
