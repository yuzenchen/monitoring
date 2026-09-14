<#
.SYNOPSIS
  維護窗口:建立 Alertmanager silence(依 client)並記錄到 incident-log,供月報區分計畫性中斷。
.EXAMPLE
  .\scripts\maint.ps1 -Client wama -Duration 2h -Comment "WordPress 核心更新"
  .\scripts\maint.ps1 -List
  .\scripts\maint.ps1 -End 3          # 提早結束(id 來自 -List)
#>
param(
    [string]$Client,
    [string]$Duration = '2h',
    [string]$Comment = '環境更新',
    [switch]$List,
    [int]$End
)
. "$PSScriptRoot\_common.ps1"

if ($List) {
    (Invoke-IncidentLog GET '/maintenance?active=true').items | Format-Table id, client, starts_at, ends_at, comment, silence_id -AutoSize
    return
}
if ($End) {
    Invoke-IncidentLog DELETE "/maintenance/$End" | Format-List
    Write-Ok "維護窗口 $End 已結束,告警恢復通知"
    return
}
if (-not $Client) { throw '需要 -Client(或 -List / -End)' }

if ($Duration -notmatch '^(\d+)([mhd])$') { throw "Duration 格式:30m / 2h / 1d" }
$minutes = [int]$Matches[1] * @{ m = 1; h = 60; d = 1440 }[$Matches[2]]

$r = Invoke-IncidentLog POST '/maintenance' @{ client = $Client; duration_minutes = $minutes; comment = $Comment; created_by = "$env:USERNAME" }
$r | Format-List
Write-Ok "已靜音 client=$Client 至 $($r.ends_at)(silence $($r.silence_id))"
Write-Host "更新完成後:.\scripts\verify.ps1 -Client $Client ,全部通過再 .\scripts\maint.ps1 -End $($r.id)"
