<#
.SYNOPSIS
  更新後驗證:對某客戶所有 HTTP/TCP/DNS 目標直接呼叫 blackbox /probe,列出結果(不等 Prometheus 週期)。
.EXAMPLE
  .\scripts\verify.ps1 -Client wama
#>
param([Parameter(Mandatory)][string]$Client)
. "$PSScriptRoot\_common.ps1"

$t = (Invoke-WebRequest -UseBasicParsing "$PrometheusUrl/api/v1/targets?state=active").Content | ConvertFrom-Json
$targets = $t.data.activeTargets | Where-Object { $_.labels.client -eq $Client -and $_.labels.job -like 'blackbox-*' }
if (-not $targets) { Write-Warn2 "Prometheus 沒有 client=$Client 的 blackbox 目標"; return }

$rows = foreach ($x in $targets) {
    $target = $x.discoveredLabels.__address__
    $module = if ($x.labels.module) { $x.labels.module } else {
        switch ($x.labels.job) { 'blackbox-tcp' { 'tcp_connect' } 'blackbox-icmp' { 'icmp' } default { 'http_2xx' } }
    }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    try {
        $body = (Invoke-WebRequest -UseBasicParsing "$BlackboxUrl/probe?module=$module&target=$([uri]::EscapeDataString($target))" -TimeoutSec 60).Content
    } catch { $body = '' }
    $sw.Stop()
    $ok = [regex]::Match($body, '(?m)^probe_success (\d)').Groups[1].Value
    $code = [regex]::Match($body, '(?m)^probe_http_status_code (\d+)').Groups[1].Value
    $cert = [regex]::Match($body, '(?m)^probe_ssl_earliest_cert_expiry ([\d.e+]+)').Groups[1].Value
    $certDays = if ($cert) { [math]::Round(([double]$cert - [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()) / 86400) } else { '' }
    [pscustomobject]@{
        service = $x.labels.service; job = $x.labels.job; module = $module; target = $target
        ok = ($ok -eq '1'); http = $code; sec = [math]::Round($sw.Elapsed.TotalSeconds, 2); cert_days = $certDays
    }
}
$rows | Format-Table -AutoSize
$bad = @($rows | Where-Object { -not $_.ok })
if ($bad.Count) { Write-Warn2 "$($bad.Count) 個目標失敗"; exit 1 } else { Write-Ok "全部 $($rows.Count) 個目標通過" }
