<#
.SYNOPSIS
  安全地寫入 secrets:用隱藏輸入提示,值不會出現在指令列、歷史紀錄或對話中。
.EXAMPLE
  .\scripts\set-secret.ps1 telegram_token
  .\scripts\set-secret.ps1 smtp_password        # Gmail 應用程式密碼(16 碼,可含空格,會自動去除)
  .\scripts\set-secret.ps1 incident_log_token -Random   # 直接產生隨機值
  .\scripts\set-secret.ps1 deadman_url
#>
param(
    [Parameter(Mandatory, Position = 0)]
    [ValidateSet('telegram_token', 'smtp_password', 'incident_log_token', 'deadman_url', 'line_channel_token')]
    [string]$Name,
    [switch]$Random
)
$ErrorActionPreference = 'Stop'
$path = Join-Path (Split-Path -Parent $PSScriptRoot) "alertmanager\secrets\$Name"

if ($Random) {
    $value = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
} else {
    $secure = Read-Host -Prompt "請貼上 $Name(輸入不會顯示)" -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $value = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    $value = $value.Trim()
    if ($Name -eq 'smtp_password') { $value = $value -replace '\s', '' }
}
if (-not $value) { throw '值為空,未寫入' }

[IO.File]::WriteAllText($path, $value, (New-Object Text.UTF8Encoding($false)))
Write-Host "已寫入 $path($($value.Length) 字元,無換行)" -ForegroundColor Green
Write-Host "接著執行 .\scripts\gen-config.ps1 重新產生設定並重載;Alertmanager 會在 reload 後讀取新值。"
