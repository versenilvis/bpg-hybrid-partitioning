#requires -Version 7.0
# Chạy trên từng máy. Chỉ dùng trong mạng Tailscale thử nghiệm riêng.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('up','init','status','stop')][string]$Action,
    [Parameter(Mandatory)][ValidateSet(1,2)][int]$Site,
    [string]$PeerIP
)
$ErrorActionPreference = 'Stop'
$name = "crdb-site$Site"
$volume = "ddbm_windows_site$Site"
$label = 'ddbm.windows.site'
$image = 'cockroachdb/cockroach:v26.4.1'

function Invoke-ClusterDocker {
    & docker @args
    if ($LASTEXITCODE -ne 0) { throw "Docker gặp lỗi khi chạy $($args[0]) trên $name." }
}

if ((Invoke-ClusterDocker info --format '{{.OSType}}') -ne 'linux') {
    throw 'Chuyển Docker Desktop sang Linux containers.'
}
$exists = $name -in @(Invoke-ClusterDocker ps -a --format '{{.Names}}')
if ($exists) {
    $container = (Invoke-ClusterDocker inspect $name | ConvertFrom-Json)[0]
    if ($container.Config.Labels.$label -ne "$Site") {
        throw "Container $name thuộc cấu hình khác. Script sẽ giữ nguyên container này."
    }
} elseif ($Action -ne 'up') {
    throw "Chưa có $name. Chạy -Action up trước."
}
if ($Action -eq 'stop') {
    Invoke-ClusterDocker stop $name
    return
}
if ($Action -eq 'up') {
    $localIP = (tailscale ip -4 | Select-Object -First 1)
    foreach ($ip in @($localIP, $PeerIP)) {
        if ($ip -notmatch '^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.([0-9]{1,3})\.([0-9]{1,3})$' -or
            [int]$Matches[2] -gt 255 -or [int]$Matches[3] -gt 255 -or ([ipaddress]$ip).ToString() -ne $ip) {
            throw 'Kiểm tra Tailscale và -PeerIP. Cần hai IPv4 Tailscale khác nhau.'
        }
    }
    if ($localIP -eq $PeerIP) { throw '-PeerIP phải là IP của máy còn lại.' }
    $join = "--join=${localIP}:26257,${PeerIP}:26257"
    if ($exists) {
        if ($join -notin $container.Config.Cmd) { throw 'IP đã thay đổi. Kiểm tra cấu hình cụm cũ.' }
        if (!$container.State.Running) { Invoke-ClusterDocker start $name }
    } else {
        if ($volume -in @(Invoke-ClusterDocker volume ls --format '{{.Name}}')) {
            throw "Đã có volume $volume. Kiểm tra dữ liệu cũ trước khi tạo cụm."
        }
        Invoke-ClusterDocker run -d --name $name --label "$label=$Site" `
            -p "${localIP}:26257:26257" -v "${volume}:/cockroach/cockroach-data" `
            $image start --insecure "--locality=site=$Site" --listen-addr=0.0.0.0:26257 `
            "--advertise-addr=${localIP}:26257" --http-addr=127.0.0.1:8080 $join
    }
    Invoke-ClusterDocker port $name 26257/tcp
    return
}
if (!$container.State.Running) { throw "Hãy khởi động lại $name bằng -Action up." }
if ($Action -eq 'init') {
    if ($Site -ne 1) { throw 'Chỉ khởi tạo cụm mới một lần trên site 1.' }
    Invoke-ClusterDocker exec $name cockroach init --insecure --host=127.0.0.1:26257
    return
}
$query = 'SELECT node_id, locality_raw, is_live FROM information_schema.crdb_nodes ORDER BY node_id'
$rows = Invoke-ClusterDocker exec $name cockroach sql --insecure --host=127.0.0.1:26257 --format=csv -e $query
$rows
$nodes = @($rows | ConvertFrom-Csv)
if ($nodes.Count -ne 2 -or $rows[1] -ne '1,site=1,YES' -or $rows[2] -ne '2,site=2,YES') {
    throw 'Cần node 1 ở site 1 và node 2 ở site 2 cùng hoạt động. Kiểm tra lại sau vài giây.'
}
