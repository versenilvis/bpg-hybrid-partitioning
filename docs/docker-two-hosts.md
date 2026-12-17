# Chuẩn bị máy A khi cả hai máy dùng Windows

Đây là phương án dự phòng nếu Docker Desktop trên máy A không kết nối được với Tailscale. Máy B dùng [PowerShell 7 và Docker Desktop](windows.md#site2) trực tiếp trên Windows.

Trên máy A, tạo một máy ảo Ubuntu 24.04 bằng [Hyper-V](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/get-started/create-a-virtual-machine-in-hyper-v) hoặc VirtualBox, bật mạng có Internet. Chạy các lệnh của máy A bằng Bash trong Ubuntu. Quy trình Bash cũ dùng IP của container PostgreSQL và mạng host. [Docker Desktop trên Windows](https://docs.docker.com/desktop/features/networking/networking-how-tos/) có giới hạn truy cập IP riêng của container Linux.

Các lệnh khởi tạo cụm đã được thử với hai container Linux trên cùng một máy. Chưa kiểm thử toàn bộ quy trình qua hai máy Windows.

Khi Ubuntu đã có Internet, làm theo [hướng dẫn cho máy A chạy Linux](linux.md). Dùng IP Tailscale của Ubuntu trong máy ảo.
