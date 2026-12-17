# Dựng cụm CockroachDB bằng PowerShell

[crdb.ps1](../src/scripts/crdb.ps1) quản lý một node trên máy đang chạy lệnh. Mỗi máy chạy Docker riêng, không cần SSH.

| Cấu hình | Máy A · site 1 | Máy B · site 2 |
|---|---|---|
| Windows–Windows | PowerShell | PowerShell |
| Linux–Windows | Bash trên Linux | PowerShell |

**Phạm vi thử nghiệm** — Đã thử khởi tạo, xem trạng thái và khởi động lại node bằng PowerShell 7 trên Docker Linux với địa chỉ mạng mô phỏng. Chưa xác nhận trên Docker Desktop và Tailscale giữa hai máy Windows thật.

Script chỉ dựng cụm. Bộ đo TN1/TN2 dùng Bash và IP nội bộ của PostgreSQL nên cần Linux ở máy A. Nếu có hai laptop Windows và cần đo, dùng [Ubuntu trong máy ảo](docker-two-hosts.md) cho A ngay từ đầu và làm theo dòng Linux–Windows.

## Chuẩn bị

- Cài PowerShell 7, Docker Desktop ở chế độ Linux containers và Tailscale trên mỗi máy Windows. Mở **PowerShell 7** tại thư mục gốc dự án.
- Dùng hai máy thử nghiệm trong cùng mạng Tailscale. Chạy `tailscale ip -4` để lấy IP mỗi máy. Mỗi bên nhập IP của **máy còn lại**.
- Cụm dùng `--insecure`. Chỉ dùng dữ liệu giả. Giới hạn TCP 26257 cho đúng hai máy bằng chính sách Tailscale và tường lửa. Không mở cổng ra Internet. Script chỉ yêu cầu Docker công bố cổng trên IP Tailscale và không mở giao diện web.
- Dùng cụm mới. Nếu tên container đã thuộc cấu hình khác, script dừng để giữ dữ liệu cũ.

## 1. Máy A

Trên Windows, chạy lần lượt, đợi node khởi động trước khi chạy `init`.

```powershell
$B = Read-Host 'IP Tailscale máy B'
.\src\scripts\crdb.ps1 -Action up -Site 1 -PeerIP $B
.\src\scripts\crdb.ps1 -Action init -Site 1
```

Trên Linux, làm theo [bước 1 và phần máy A ở bước 2](docker-two-hosts.md) thay cho hai lệnh PowerShell. Chỉ chạy `init` một lần cho cụm mới. Khi thấy `Cluster successfully initialized`, chuyển sang B.

## 2. Máy B

```powershell
$A = Read-Host 'IP Tailscale máy A'
Test-NetConnection -ComputerName $A -Port 26257
.\src\scripts\crdb.ps1 -Action up -Site 2 -PeerIP $A
.\src\scripts\crdb.ps1 -Action status -Site 2
```

Nếu `TcpTestSucceeded` là `False`, kiểm tra kết nối tới A trước khi bật B. Chờ vài giây rồi chạy lại `status` nếu B đang gia nhập cụm. Kết quả mong đợi gồm hai dòng sau.

```text
1,site=1,YES
2,site=2,YES
```

Trên A chạy Windows, kiểm tra chiều ngược lại.

```powershell
Test-NetConnection -ComputerName $B -Port 26257
.\src\scripts\crdb.ps1 -Action status -Site 1
```

Nếu A chạy Linux, quay lại bước kiểm tra hai node và cấu hình một bản sao ở [hướng dẫn Docker](docker-two-hosts.md) trước khi nạp TPC-C. Chỉ chuyển sang đo khi cả hai node hoạt động. Không chạy `crdb.sh up` hoặc `reset` trên cụm này.

## Dừng và chạy lại

Ví dụ trên B, lệnh sau dừng container và giữ volume.

```powershell
.\src\scripts\crdb.ps1 -Action stop -Site 2
```

Dùng `-Site 1` cho A chạy Windows. Để mở lại, chạy lệnh `up` trên từng máy với IP cũ rồi kiểm tra `status`. Không chạy lại `init`.

Nếu gặp lỗi, xem `docker logs --tail 40 crdb-site2` và `docker port crdb-site2 26257/tcp` trên B. Đổi thành `crdb-site1` trên A chạy Windows. Nếu Docker Desktop không gắn được cổng vào IP Tailscale, dùng [máy ảo Ubuntu](docker-two-hosts.md) thay vì mở cổng trên mọi địa chỉ.
