# Thực nghiệm phân vùng TPC-C trên hai máy

So sánh hai cách khởi tạo phân vùng trên cùng một cụm CockroachDB. Pipeline **BPG thay thế** dùng BPG để gán các mảnh ngang lên hai máy. Pipeline **Thuần NewSQL** dùng Algorithm 5. Cả hai tiếp tục với cùng bước tối ưu NewSQL trong TN2. [Thiết kế thực nghiệm và các độ đo](https://github.com/versenilvis/bpg-hybrid-partitioning/issues/9)

Mỗi pipeline chạy qua cả hai thí nghiệm. TN1 đo ở thời điểm vừa chia và nạp dữ liệu lên hai máy. TN2 dùng cách chia đó làm đầu vào, áp dụng bước chia lại của NewSQL rồi đo trên dữ liệu đã triển khai sau tối ưu.

| Pipeline | TN1 · Giao dịch liên máy | TN2 · Giao dịch liên máy |
|---|---:|---:|
| Thuần NewSQL | 111/119 (93,28%) | 115/119 (96,64%) |
| BPG thay thế | 109/119 (91,60%) | 109/119 (91,60%) |

## Môi trường và dữ liệu

- Site 1 là máy chính, dùng AMD Ryzen 7 PRO 7840HS, 16 luồng CPU và khoảng 31 GiB RAM. Site 2 là VPS, dùng Intel Xeon Platinum 8255C, 2 vCPU và khoảng 7,5 GiB RAM. Hai site kết nối qua Tailscale và chạy CockroachDB v26.4.1. Tám gói ping kiểm tra trước khi đo có RTT trung bình 49,82 ms.
- Dữ liệu là TPC-C với hai warehouse. BenchBase sinh giao dịch trên cùng snapshot CockroachDB. Có 20 giao dịch để khởi tạo phân vùng, 16 giao dịch riêng để tối ưu và 119 giao dịch riêng để kiểm thử. Các log có đơn mới xuất phát từ cả hai warehouse.
- Sau khi áp dụng 20 giao dịch huấn luyện, hai bản dữ liệu dùng cho TN1 có cùng 1.080.818 dòng. Thuần NewSQL gán 448 dòng từ log huấn luyện. Với 1.080.370 dòng còn lại, khóa warehouse lẻ đi site 1 và khóa chẵn đi site 2. Bảng `item` dùng ID mặt hàng theo cùng quy tắc. BPG dùng điều kiện phân mảnh để gán toàn bộ dữ liệu. Hai pipeline dùng cùng quy tắc cho dòng mới.

## TN1 · Cách chia ban đầu

Phát lại cùng 119 giao dịch, gồm 2.908 câu SQL, trên từng cách chia trước khi áp dụng bước tối ưu. Đếm giao dịch liên máy bằng dấu vết truy cập dữ liệu của các chỉ mục chính trên CockroachDB. Mỗi giao dịch truy cập dữ liệu trên cả hai site được tính một lần. Runner đối chiếu kết quả SQL giữa hai phương án trước khi chấp nhận số đo.

- Thuần NewSQL phân bố 545.224 dòng ở site 1 và 535.594 dòng ở site 2.
- BPG thay thế phân bố 327.278 dòng ở site 1 và 753.540 dòng ở site 2.

Đã đối chiếu vị trí toàn bộ các range của chỉ mục chính thuộc hai phân vùng trên cả hai bản dữ liệu. Mỗi pipeline có 9 range ở site 1 và 9 range ở site 2.

### Kết quả TN1

Kết quả SQL khớp ở cả 119 giao dịch. Trong số đó, 101 giao dịch liên máy ở cả hai cách chia, 10 giao dịch chỉ liên máy ở Thuần NewSQL và 8 giao dịch chỉ liên máy ở BPG. Trên tập kiểm thử này, BPG giảm ròng 2 giao dịch liên máy, tương đương 1,68 điểm phần trăm. Mức chênh lệch quan sát được còn nhỏ và cần thêm workload để đánh giá khả năng lặp lại.

Cả hai cách chia đều có 59/59 giao dịch tạo đơn liên máy. BPG giảm giao dịch thanh toán liên máy từ 50/50 xuống 40/50. BPG đồng thời có thêm tám giao dịch liên máy trong hai nhóm giao hàng và tra cứu đơn hàng. Sự khác nhau giữa các nhóm này giải thích vì sao tổng số giao dịch liên máy chỉ chênh hai.

## TN2 · Sau tối ưu NewSQL

Cả hai pipeline áp dụng Algorithms 2, 3 và 4 lên cùng 1.685 giá trị cột thuộc các dòng được truy cập trong 16 giao dịch tối ưu. Mỗi nhánh dùng hai vòng, xét một hop và tối đa 64 bước mỗi vòng. Phần dữ liệu đưa vào tối ưu dùng chung giới hạn 1.685 giá trị mỗi site và tối đa 337 bản sao. Các cột khóa và cột tra cứu cần thiết được giữ trong bảng nguồn.

- Thuần NewSQL chuyển 41 giá trị cột sang site kia, giữ 1.644 giá trị tại site ban đầu và tạo 0 bản sao.
- BPG thay thế chuyển 153 giá trị cột sang site kia, giữ 1.458 giá trị tại site ban đầu và gán 74 giá trị cho cả hai site.

Các mảnh được lưu trên site do thuật toán chọn. Kiểm tra sau triển khai xác nhận đủ 1.685 giá trị ở mỗi phương án, 74 cặp bản sao của BPG có cùng giá trị và các ô đã chuyển trong bảng nguồn đều được xóa giá trị. Bảng nguồn giữ khóa và những cột còn lại.

BenchBase gửi giao dịch TPC-C mới đến một gateway PostgreSQL chung. Gateway chuyển yêu cầu đến site giữ dữ liệu tương ứng, ghép lại các cột khi đọc dòng và cập nhật các bản sao khi ghi. Dữ liệu của hai site nằm trên CockroachDB. Thời gian đo bao gồm thời gian xử lý tại gateway. Tỷ lệ liên máy sau tối ưu được lấy từ một lượt phát lại riêng cùng 119 giao dịch và đếm site theo định tuyến của gateway.

Ở cả hai nhánh TN2, truy vấn StockLevel lấy danh sách mã mặt hàng trong các đơn gần đây trước, rồi dùng danh sách đó để đọc tồn kho. Cách viết này giữ phép đếm của TPC-C và giúp gateway đọc đúng các mặt hàng cần kiểm tra. Lượt phát lại đối chiếu kết quả của câu truy vấn này với kết quả gốc trong TN1.

Với mỗi phương án, BenchBase chạy ở hai mức tải, 4 và 16 client. Mỗi mức tải chạy ba lượt, mỗi lượt dùng một bản sao mới từ snapshot tương ứng, làm nóng 10 giây và đo 45 giây. Các bản sao được khôi phục trước. Nếu một range còn ở sai site sau khi khôi phục, runner chuyển range đó rồi đối chiếu lại vị trí. Các lượt bấm giờ chạy lần lượt để tránh tranh tài nguyên với quá trình khôi phục. [Lệnh di chuyển range trong CockroachDB](https://www.cockroachlabs.com/docs/stable/alter-range)

Hai nhánh dùng cùng seed ở từng lượt lặp và cùng tỷ lệ các loại giao dịch TPC-C. TPS tính từ số giao dịch commit trong khoảng đo. p95 tính từ các giao dịch commit, bao gồm thời gian retry. Báo cáo dùng trung vị của ba lượt cho từng độ đo.

### Giao dịch liên máy sau tối ưu

Cả hai phương án trả về kết quả SQL khớp TN1 ở đủ 119 giao dịch. Trong TN2, BPG có ít hơn 6 giao dịch liên máy, tương đương 5,04 điểm phần trăm. BPG có 40/50 giao dịch thanh toán liên máy so với 50/50 ở Thuần NewSQL. Ở nhóm tra cứu đơn hàng, kết quả là 4/4 với BPG và 0/4 với Thuần NewSQL. Hai nhánh có cùng số giao dịch liên máy ở ba nhóm còn lại.

Khi đối chiếu từng giao dịch với TN1, danh sách giao dịch liên máy của BPG giữ nguyên. Với Thuần NewSQL, bốn giao dịch giao hàng được ghi nhận thêm là liên máy. TN1 đếm site từ dấu vết truy cập dữ liệu của CockroachDB, còn TN2 đếm site từ quyết định định tuyến của gateway. Vì cách đếm khác nhau, chênh lệch giữa TN1 và TN2 có thể đến từ cả cách chia lại dữ liệu lẫn cách ghi nhận site truy cập.

### TPS và độ trễ p95 sau tối ưu

| Pipeline | TPS · 4 client | p95 · 4 client (ms) | TPS · 16 client | p95 · 16 client (ms) |
|---|---:|---:|---:|---:|
| Thuần NewSQL | 0,644 | 11.632,09 | 0,804 | 14.908,60 |
| BPG thay thế | 0,467 | 13.866,51 | 0,133 | 19.044,68 |

Đã đối chiếu đủ 12 lượt với tệp mẫu của BenchBase. Các lượt có khoảng đo từ 45 đến 46 giây theo thời gian BenchBase ghi nhận, chạy tuần tự và đều không ghi nhận lỗi SQL ngoài dự kiến.

Ở mức 4 client, số giao dịch commit trong ba lượt lần lượt là 24, 44, 29 với Thuần NewSQL và 21, 16, 22 với BPG. Ở mức 16 client, số tương ứng là 42, 31, 37 và 5, 6, 8. Với 5–8 mẫu mỗi lượt, p95 của BPG ở mức 16 client là độ trễ của giao dịch chậm nhất trong lượt đó. Trung vị p95 ở cấu hình này vì vậy rất nhạy với từng giao dịch.

## Kết luận

Trên tập kiểm thử này, BPG giảm tỷ lệ giao dịch liên máy so với Thuần NewSQL ở cả cách chia ban đầu và cách chia sau tối ưu. Mức giảm ở TN1 là 1,68 điểm phần trăm. Sau tối ưu, Thuần NewSQL đạt TPS cao hơn và p95 thấp hơn ở cả hai mức tải đã đo. Tỷ lệ liên máy được tính trên tập phát lại cố định, còn hiệu năng được đo bằng các giao dịch mới chạy đồng thời qua gateway.

Kết quả phản ánh cấu hình hai warehouse, máy chính và VPS có cấu hình khác nhau, cùng đường mạng và gateway đã mô tả. Thời gian đo ngắn và số mẫu thấp ở một số lượt giới hạn khả năng khái quát kết quả p95.

Số liệu từng lượt, số mẫu commit và đường dẫn đến dữ liệu thô nằm trong `src/result/issue9/final/tn2-verified-results.json`.
