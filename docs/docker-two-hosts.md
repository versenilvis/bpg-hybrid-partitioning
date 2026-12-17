# Chuẩn bị Ubuntu trên Windows

| Hai máy vật lý | Máy A · site 1, chạy thực nghiệm | Máy B · site 2 |
|---|---|---|
| Windows và Windows | Ubuntu trong máy ảo | Ubuntu trong máy ảo |
| Windows và Linux | Linux trực tiếp | Ubuntu trong máy ảo trên Windows |

Trên mỗi máy Windows, tạo một máy ảo Ubuntu 24.04 bằng [Hyper-V](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/get-started/create-a-virtual-machine-in-hyper-v) hoặc VirtualBox, bật mạng có Internet. Chạy các lệnh bên dưới bằng Bash trong Linux. Máy A cần truy cập trực tiếp IP của container PostgreSQL và dùng mạng host. [Docker Desktop trên Windows](https://docs.docker.com/desktop/features/networking/networking-how-tos/) có giới hạn truy cập IP riêng của container Linux.

Các lệnh khởi tạo cụm đã được thử với hai container Linux trên cùng một máy. Chưa kiểm thử toàn bộ quy trình qua hai máy Windows.

Khi Ubuntu đã có Internet, quay lại [bước 2 trong README](../README.md#cluster). Dùng IP Tailscale của Ubuntu trong máy ảo.

Nếu chỉ muốn dựng cụm trực tiếp trên Windows, xem [script PowerShell](windows.md). Script này chưa chạy được toàn bộ TN1 và TN2 trên Windows thuần.
