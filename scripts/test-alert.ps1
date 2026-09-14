<#
.SYNOPSIS
  端到端告警測試:加入一個必定 404 的目標,約 3 分鐘後應收到 HttpStatusError;-Remove 移除後應收到 RESOLVED。
.EXAMPLE
  .\scripts\test-alert.ps1 -Client wama          # 開始測試
  .\scripts\test-alert.ps1 -Client wama -Remove  # 結束測試
#>
param([Parameter(Mandatory)][string]$Client, [switch]$Remove)
. "$PSScriptRoot\_common.ps1"
$file = Join-Path $Root "prometheus\targets\http\$Client.test.yml"

if ($Remove) {
    if (Test-Path $file) { Remove-Item $file; Write-Ok "已移除 $file" } else { Write-Warn2 "測試目標不存在" }
    Invoke-WebRequest -Method POST -Uri "$PrometheusUrl/-/reload" -UseBasicParsing | Out-Null
    Write-Host "約 1-2 分鐘後應收到 RESOLVED 通知;.\scripts\inc.ps1 list -All -Client $Client 可看 resolved_at"
    return
}

# 從既有 http 目標抄 tier / project / hosting,確保路由正確
$src = Get-Item (Join-Path $Root "prometheus\targets\http\$Client.yml") -ErrorAction SilentlyContinue
if (-not $src) { throw "找不到 $Client 的 http targets" }
$txt = Get-Content $src.FullName -Raw
$tier = [regex]::Match($txt, '(?m)^\s*tier:\s*(\S+)').Groups[1].Value
$project = [regex]::Match($txt, '(?m)^\s*project:\s*(\S+)').Groups[1].Value
$hosting = [regex]::Match($txt, '(?m)^\s*hosting:\s*(\S+)').Groups[1].Value

@"
# 告警測試用,測完請用 scripts\test-alert.ps1 -Client $Client -Remove 移除
- targets:
    - https://yuzenchen.github.io/petsnack/__alert_test_404__
  labels:
    client: $Client
    project: $project
    service: alert-test
    env: prod
    tier: $tier
    hosting: $hosting
    module: http_2xx
"@ | Set-Content -Path $file -Encoding utf8
Invoke-WebRequest -Method POST -Uri "$PrometheusUrl/-/reload" -UseBasicParsing | Out-Null
Write-Ok "已加入測試目標(tier=$tier),Prometheus 已 reload"
Write-Host @"
接下來:
  1. ~1 分鐘:http://localhost:9090/targets 出現 alert-test(DOWN)
  2. ~3 分鐘:http://localhost:9090/alerts HttpStatusError firing → Alertmanager → 內部 TG$(if ($tier -ne 'basic') { ' + 客戶 TG/Email' })
  3. .\scripts\inc.ps1 list -Client $Client 應看到事件;.\scripts\inc.ps1 ack <id> 記回覆
  4. 測完:.\scripts\test-alert.ps1 -Client $Client -Remove
"@
