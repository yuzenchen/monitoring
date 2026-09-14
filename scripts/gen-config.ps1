<#
.SYNOPSIS
  依 clients/clients.yml 產生 alertmanager.yml / blackbox.yml / dns、domain targets,做 lint 與設定檢查,並熱重載。
.EXAMPLE
  .\scripts\gen-config.ps1            # 產生 + 檢查 + reload
  .\scripts\gen-config.ps1 -NoReload  # 只產生與檢查
  .\scripts\gen-config.ps1 -CheckOnly # 不寫檔,只顯示會改哪些
#>
param([switch]$NoReload, [switch]$CheckOnly)
. "$PSScriptRoot\_common.ps1"
Set-Location $Root
$ErrorActionPreference = 'Continue'   # docker 的進度訊息走 stderr,Stop 模式會誤判為錯誤;改以 $LASTEXITCODE 判斷

Write-Step "產生設定(tools 容器)"
$args_ = @('tools/gen_config.py'); if ($CheckOnly) { $args_ += '--check-only' }
docker compose --profile tools run --rm --build tools @args_
if ($LASTEXITCODE -ne 0) { throw "gen_config 失敗" }
if ($CheckOnly) { return }

& "$PSScriptRoot\check-config.ps1"
if (-not $NoReload) { & "$PSScriptRoot\reload.ps1" }
