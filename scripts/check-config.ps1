<# 用官方 image 內的 promtool / amtool 檢查設定與規則(不需本機安裝) #>
. "$PSScriptRoot\_common.ps1"
Set-Location $Root
$ErrorActionPreference = 'Continue'   # docker 的進度訊息走 stderr,Stop 模式會誤判為錯誤;改以 $LASTEXITCODE 判斷

Write-Step "promtool check config + rules"
docker run --rm -v "${Root}\prometheus:/etc/prometheus:ro" --entrypoint promtool prom/prometheus:v2.55.1 check config /etc/prometheus/prometheus.yml
if ($LASTEXITCODE -ne 0) { throw "prometheus.yml 檢查失敗" }
Write-Ok "prometheus.yml / rules 通過"

Write-Step "amtool check-config"
if (-not (Test-Path "$Root\alertmanager\alertmanager.yml")) { throw "alertmanager/alertmanager.yml 不存在,請先跑 gen-config.ps1" }
docker run --rm -v "${Root}\alertmanager:/etc/alertmanager:ro" --entrypoint amtool prom/alertmanager:v0.27.0 check-config /etc/alertmanager/alertmanager.yml
if ($LASTEXITCODE -ne 0) { throw "alertmanager.yml 檢查失敗" }
Write-Ok "alertmanager.yml / templates 通過"
