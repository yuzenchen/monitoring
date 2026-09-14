# LINE 通知需求(Phase 2,尚未實作)

## 決策紀錄
- 2026-09-14:客戶通知管道為 Telegram 與 LINE 並行、Email 同步。Phase 1 先做 Telegram + Email,LINE 只留介面。
- LINE Notify 已於 2025 年終止服務,**只能走 LINE Messaging API**(Official Account)。

## 已預留的介面
| 位置 | 內容 |
|---|---|
| `clients/clients.yml` → `clients[].line` | `{ type: group \| user, id: "C..." / "U..." }`,目前 `null` |
| `alertmanager/secrets/line_channel_token` | Channel access token(long-lived) |
| `tools/templates/alertmanager.yml.j2` | 客戶 `line` 有值時,receiver 自動加 webhook → `incident-log:8080/line/push` |
| `incident-log/app/notify.py::line_push` | 已實作 Messaging API push;token 缺少時回 `line_not_configured`,通知記錄為 `skipped` |
| `incident-log /notify` | `channels: ["line"]` 即可送 |

## 上線前要做的事
1. 建立 LINE Official Account 與 Messaging API channel,取得 **Channel access token**。
2. 把官方帳號加入客戶群組;取得 **群組 ID**:需要一次性開 webhook 收 `join` 事件(建議 `cloudflared tunnel` 暫時把 incident-log 對外,加一個 `/line/webhook` 端點記錄 `source.groupId`)。
3. `clients.yml` 填 `line: { type: group, id: "C..." }`,secrets 放 token,跑 `scripts\gen-config.ps1`。
4. 注意 push 訊息**免費額度每月 200 則**(Communication 方案);告警 + 月報量要估算,超過需升級方案或只送 critical。
5. LINE 訊息不支援 HTML,`_line_text()` 已用純文字格式。

## 待決
- 客戶群組內是否也要 AI 應答(需 webhook 常駐對外,與 Telegram 的 hermes 路徑不同)。
- 回覆(ack)在 LINE 端如何記錄:目前只有 Telegram 指令 / PowerShell 兩條路。
