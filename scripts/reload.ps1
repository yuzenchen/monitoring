<# 熱重載 Prometheus 與 Alertmanager(blackbox 需 restart 才會讀新 module) #>
param([switch]$Blackbox)
. "$PSScriptRoot\_common.ps1"
Set-Location $Root

Write-Step "reload Prometheus"
Invoke-WebRequest -Method POST -Uri "$PrometheusUrl/-/reload" -UseBasicParsing | Out-Null
Write-Ok "Prometheus"

Write-Step "reload Alertmanager"
Invoke-WebRequest -Method POST -Uri "$AlertmanagerUrl/-/reload" -UseBasicParsing | Out-Null
Write-Ok "Alertmanager"

Write-Step "reload Blackbox"
try {
    Invoke-WebRequest -Method POST -Uri "$BlackboxUrl/-/reload" -UseBasicParsing | Out-Null
    Write-Ok "Blackbox"
} catch {
    Write-Warn2 "Blackbox reload 失敗,改用 restart"
    docker compose restart blackbox | Out-Null
}
