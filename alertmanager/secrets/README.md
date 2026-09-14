# secrets

此目錄除 `*.example` 與本檔外全部 gitignored。每個檔案只放一個值、**不要有換行**(用 `-NoNewline`)。

| 檔案 | 內容 | 必要 |
|---|---|---|
| `telegram_token` | BotFather 給的 bot token | 是 |
| `smtp_password` | Gmail 應用程式密碼(16 碼,去空格) | Email 通知需要 |
| `incident_log_token` | 任意長隨機字串,Alertmanager → incident-log 的 Bearer | 是 |
| `deadman_url` | healthchecks.io 的 ping URL | 選填,沒有就不啟用死人開關 |

產生方式(建議用 `scripts\set-secret.ps1 <name>`,隱藏輸入;或手動):
```powershell
Set-Content alertmanager\secrets\telegram_token '123456789:AA...' -NoNewline -Encoding ascii
Set-Content alertmanager\secrets\smtp_password 'abcdefghijklmnop' -NoNewline -Encoding ascii
Set-Content alertmanager\secrets\incident_log_token ([guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')) -NoNewline -Encoding ascii
```
