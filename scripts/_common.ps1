# 共用函式(由其他 scripts dot-source)
$ErrorActionPreference = 'Stop'
$script:Root = Split-Path -Parent $PSScriptRoot
$script:IncidentLogUrl = 'http://127.0.0.1:8080'
$script:PrometheusUrl  = 'http://localhost:9090'
$script:AlertmanagerUrl = 'http://localhost:9093'
$script:BlackboxUrl = 'http://localhost:9115'

function Get-IncidentLogToken {
    $p = Join-Path $script:Root 'alertmanager\secrets\incident_log_token'
    if (-not (Test-Path $p)) { throw "找不到 $p,請依 alertmanager/secrets/README.md 建立" }
    (Get-Content $p -Raw).Trim()
}

function Invoke-IncidentLog {
    param(
        [Parameter(Mandatory)][string]$Method,
        [Parameter(Mandatory)][string]$Path,
        $Body = $null,
        [switch]$Raw
    )
    $headers = @{ Authorization = "Bearer $(Get-IncidentLogToken)" }
    $params = @{ Method = $Method; Uri = "$script:IncidentLogUrl$Path"; Headers = $headers; UseBasicParsing = $true }
    if ($null -ne $Body) {
        $params.ContentType = 'application/json; charset=utf-8'
        $params.Body = [System.Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 10))
    }
    try {
        $resp = Invoke-WebRequest @params
    } catch {
        $r = $_.Exception.Response
        if ($r) {
            $reader = New-Object IO.StreamReader($r.GetResponseStream())
            throw "HTTP $([int]$r.StatusCode): $($reader.ReadToEnd())"
        }
        throw
    }
    # PS 5.1 對沒有 charset 的回應預設用 ISO-8859-1 解碼,中文會變亂碼 → 一律以 UTF-8 重新解碼
    $ms = New-Object IO.MemoryStream
    $resp.RawContentStream.Position = 0
    $resp.RawContentStream.CopyTo($ms)
    $text = [Text.Encoding]::UTF8.GetString($ms.ToArray())
    if ($Raw) { return $text }
    $text | ConvertFrom-Json
}

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "    OK  $msg" -ForegroundColor Green }
function Write-Warn2($msg){ Write-Host "    !!  $msg" -ForegroundColor Yellow }
