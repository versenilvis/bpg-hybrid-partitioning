# Chạy Docker trên hai máy có Windows

**Dùng PowerShell trực tiếp trên Windows** theo [hướng dẫn dựng cụm](windows.md). Với Windows–Linux, đặt máy Linux làm site 1 để chạy BenchBase. Với hai máy Windows, nếu cần đo cả TN1 và TN2, dùng máy ảo Ubuntu như bên dưới.

| Hai máy vật lý | Máy A · site 1, chạy thực nghiệm | Máy B · site 2 |
|---|---|---|
| Windows và Windows | Ubuntu trong máy ảo | Ubuntu trong máy ảo |
| Windows và Linux | Linux trực tiếp | Ubuntu trong máy ảo trên Windows |

Trên mỗi máy Windows, tạo một máy ảo Ubuntu 24.04 bằng [Hyper-V](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/get-started/create-a-virtual-machine-in-hyper-v) hoặc VirtualBox, bật mạng có Internet. Chạy các lệnh bên dưới bằng Bash trong Linux. Máy A cần truy cập trực tiếp IP của container PostgreSQL và dùng mạng host. [Docker Desktop trên Windows](https://docs.docker.com/desktop/features/networking/networking-how-tos/) có giới hạn truy cập IP riêng của container Linux.

Các lệnh khởi tạo cụm đã được thử với hai container Linux trên cùng một máy. Chưa kiểm thử toàn bộ quy trình qua hai máy Windows.

Khi mỗi máy đã có môi trường Linux, tiếp tục từ bước 1 trong [hướng dẫn Linux trên hai máy](linux.md). Dùng IP Tailscale của Ubuntu trong máy ảo.
