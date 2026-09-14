# clients/

| 檔案 | 進 git | 說明 |
|---|---|---|
| `clients.example.yml` | 是 | 範本 |
| `clients.yml` | **否** | 實際客戶登錄檔(含 chat_id / email) |
| `holidays_tw.yml` | 是 | 假日表,基本維運 SLA 營業日計算 |
| `usage/<slug>-YYYY-MM.yml` | 否 | 月報用量章節(手填;有 API 的日後自動化) |

## 新增客戶 SOP

1. 在 `clients.yml` 的 `clients:` 加一筆(slug、tier、telegram_chat_id、emails、domains)。
2. 建 `prometheus/targets/<slug>/<slug>-http.yml`(從 `targets/_template/` 複製),label 的 `client`、`tier` 要與 clients.yml 一致。
3. 執行 `scripts\gen-config.ps1`:產生 alertmanager 路由、blackbox DNS 模組、dns/domain targets,並跑 lint 與 config 檢查。
4. 執行 `scripts\reload.ps1` 熱重載 Prometheus 與 Alertmanager。
5. 開 http://localhost:9090/targets 確認新目標 UP;依 README「告警測試」做一次端到端驗證。

## usage 檔格式

```yaml
# clients/usage/wama-2026-09.yml
items:
  - name: Render 後端主機
    amount: 0
    unit: USD
    note: Free 方案
  - name: Supabase 資料庫
    amount: 25
    unit: USD
    note: Pro 方案,含 8GB
```
