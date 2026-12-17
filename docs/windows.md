# Dựng cụm CockroachDB bằng PowerShell

[crdb.ps1](../src/scripts/crdb.ps1) quản lý một node trên máy đang chạy lệnh. Mỗi máy chạy Docker riêng, không cần SSH.

| Cấu hình | Máy A · site 1 | Máy B · site 2 |
|---|---|---|
| Windows–Windows | PowerShell | PowerShell |
| Linux–Windows | Bash trên Linux | PowerShell |

**Phạm vi thử nghiệm** - Đã thử khởi tạo, xem trạng thái và khởi động lại node bằng PowerShell 7 trên Docker Linux với địa chỉ mạng mô phỏng. Chưa xác nhận trên Docker Desktop và Tailscale giữa hai máy Windows thật.

Script chỉ dựng cụm. Bộ đo TN1/TN2 dùng Bash và IP nội bộ của PostgreSQL nên cần Linux ở máy A. Nếu có hai laptop Windows và cần đo, dùng [Ubuntu trong máy ảo](docker-two-hosts.md) cho A ngay từ đầu và làm theo dòng Linux–Windows.

<a id="prepare"></a>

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

Trên Linux, làm theo [bước 1 và phần máy A ở bước 2](linux.md) thay cho hai lệnh PowerShell. Chỉ chạy `init` một lần cho cụm mới. Khi thấy `Cluster successfully initialized`, chuyển sang B.

<a id="site2"></a>

## 2. Máy B chạy Windows

Sau khi máy A khởi tạo xong, mở PowerShell 7 tại thư mục gốc của bản clone trên B. Dùng Docker Desktop ở chế độ Linux containers và kết nối Tailscale như [phần chuẩn bị](#prepare). Không cần cài Ubuntu trên B.

```powershell
$A = Read-Host 'IP Tailscale máy A'
if (!(Test-NetConnection -ComputerName $A -Port 26257 -InformationLevel Quiet)) {
    throw 'Kiểm tra kết nối Tailscale và cổng 26257 trên máy A.'
}
.\src\scripts\crdb.ps1 -Action up -Site 2 -PeerIP $A
.\src\scripts\crdb.ps1 -Action status -Site 2
```

Chờ vài giây rồi chạy lại `status` nếu B đang gia nhập cụm. Kết quả mong đợi gồm hai dòng sau.

```text
1,site=1,YES
2,site=2,YES
```

Nếu A chạy Linux hoặc Ubuntu trong máy ảo, quay lại [cấu hình và kiểm tra cụm trên A](linux.md#verify).

Chỉ khi A cũng chạy PowerShell trực tiếp, kiểm tra chiều ngược lại.

```powershell
Test-NetConnection -ComputerName $B -Port 26257
.\src\scripts\crdb.ps1 -Action status -Site 1
```

Chỉ chuyển sang đo khi cả hai node hoạt động. Không chạy `crdb.sh up` hoặc `reset` trên cụm này.

## Dừng và chạy lại

Ví dụ trên B, lệnh sau dừng container và giữ volume.

```powershell
.\src\scripts\crdb.ps1 -Action stop -Site 2
```

Dùng `-Site 1` cho A chạy Windows. Để mở lại, chạy lệnh `up` trên từng máy với IP cũ rồi kiểm tra `status`. Không chạy lại `init`.

Nếu gặp lỗi, xem `docker logs --tail 40 crdb-site2` và `docker port crdb-site2 26257/tcp` trên B. Đổi thành `crdb-site1` trên A chạy Windows. Nếu Docker Desktop không gắn được cổng vào IP Tailscale, dùng [máy ảo Ubuntu](docker-two-hosts.md) thay vì mở cổng trên mọi địa chỉ.
