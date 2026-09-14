<#
.SYNOPSIS
  事件(incident)操作:列表 / 檢視 / 回覆 / 開始處理 / 備註 / 升級 / 結案。
.EXAMPLE
  .\scripts\inc.ps1 list                    # 未恢復事件
  .\scripts\inc.ps1 list -All -Client wama  # 含已恢復
  .\scripts\inc.ps1 show 12                 # 或 show INC-20260914-001
  .\scripts\inc.ps1 ack 12 -Note "已聯絡客戶"
  .\scripts\inc.ps1 handling 12
  .\scripts\inc.ps1 note 12 -Note "Render 部署失敗,回滾中"
  .\scripts\inc.ps1 escalate 12
  .\scripts\inc.ps1 resolve 12              # 僅手動事件;Alertmanager 事件自動結案
  .\scripts\inc.ps1 manual -Client wama -Note "客戶回報後台無法登入"
#>
param(
    [Parameter(Mandatory, Position = 0)][ValidateSet('list', 'show', 'ack', 'handling', 'note', 'escalate', 'resolve', 'manual', 'report')]
    [string]$Action,
    [Parameter(Position = 1)][string]$Id,
    [string]$Client,
    [string]$Note,
    [string]$Actor = "human:$env:USERNAME",
    [string]$Month,
    [ValidateSet('json', 'md', 'html')][string]$Format = 'md',
    [switch]$All
)
. "$PSScriptRoot\_common.ps1"

function Ref-Body {
    $b = @{ actor = $Actor }
    if ($Id -match '^\d+$') { $b.id = [int]$Id } elseif ($Id) { $b.ref = $Id }
    if ($Note) { $b.note = $Note }
    $b
}

switch ($Action) {
    'list' {
        $q = @(); if (-not $All) { $q += 'open=true' }; if ($Client) { $q += "client=$Client" }
        $r = Invoke-IncidentLog GET ("/incidents" + ($(if ($q) { '?' + ($q -join '&') } else { '' })))
        $r.items | Select-Object id, ref, client, tier, severity, summary,
            @{n = 'fired'; e = { ([datetime]$_.fired_at).ToLocalTime().ToString('MM-dd HH:mm') } },
            @{n = 'ack'; e = { $_.ack_status } },
            @{n = 'handling'; e = { $_.handling_status } },
            @{n = 'resolved'; e = { if ($_.resolved_at) { ([datetime]$_.resolved_at).ToLocalTime().ToString('MM-dd HH:mm') } else { '-' } } } |
            Format-Table -AutoSize
    }
    'show' {
        if (-not $Id) { throw '需要 id 或 ref' }
        if ($Id -notmatch '^\d+$') {
            $found = (Invoke-IncidentLog GET "/incidents?limit=1000").items | Where-Object ref -eq $Id | Select-Object -First 1
            if (-not $found) { throw "找不到 $Id" }; $Id = $found.id
        }
        $r = Invoke-IncidentLog GET "/incidents/$Id"
        $r | Select-Object id, ref, client, client_name, tier, severity, alertname, summary, instance, fired_at, acked_at, ack_actor,
            ack_due, ack_status, handling_at, handling_due, handling_status, resolved_at, in_maintenance | Format-List
        Write-Host "--- 時間軸"; $r.events | Format-Table at, kind, actor, note -AutoSize
        Write-Host "--- 通知"; $r.notifications | Format-Table sent_at, channel, target, status, error -AutoSize
    }
    'ack'      { Invoke-IncidentLog POST '/ack' (Ref-Body) | Select-Object id, ref, acked_at, ack_actor, ack_status | Format-List }
    'handling' { Invoke-IncidentLog POST '/handling' (Ref-Body) | Select-Object id, ref, handling_at, handling_status | Format-List }
    'escalate' { Invoke-IncidentLog POST '/escalate' (Ref-Body) | Select-Object id, ref, escalated_at | Format-List }
    'resolve'  { Invoke-IncidentLog POST '/resolve' (Ref-Body) | Select-Object id, ref, resolved_at | Format-List }
    'note'     { if (-not $Note) { throw '需要 -Note' }; Invoke-IncidentLog POST '/note' (Ref-Body) | Format-List }
    'manual' {
        if (-not $Client -or -not $Note) { throw '需要 -Client 與 -Note(問題摘要)' }
        Invoke-IncidentLog POST '/incidents/manual' @{ client = $Client; summary = $Note; source = 'manual'; actor = $Actor } |
            Select-Object id, ref, client, tier, fired_at, acked_at, ack_actor | Format-List
    }
    'report' {
        if (-not $Client) { throw '需要 -Client' }
        $q = "client=$Client&format=$Format"; if ($Month) { $q += "&month=$Month" }
        Invoke-IncidentLog GET "/report/monthly?$q" -Raw
    }
}
