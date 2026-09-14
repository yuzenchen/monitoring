# 維運監控與回報系統

對應《網站維運服務合約書》三個等級(基本 / 進階 SLA / 代理人)的外部黑箱監控、分級告警、SLA 事件紀錄與客戶月報。
docker compose 一鍵啟動,Windows 本機先跑,之後可整包搬到 Linux 主機。

```
探測  Prometheus + Blackbox(HTTP/TCP/DNS/ICMP)+ domain_exporter(網域到期)+ node_exporter/cAdvisor(VPS 選配)
告警  Alertmanager:依 clients.yml 的 tier 分三條路由 → 客戶 Telegram / Email(進階、代理人)+ 內部值班
紀錄  incident-log(FastAPI + SQLite):每則告警的觸發 / 回覆 / 開始處理 / 恢復時間戳、SLA 判定、維護窗口、月報
儀表  Grafana(Blackbox Overview)
```

設計文件:[docs/架構設計.md](docs/架構設計.md)。LINE 通知需求(Phase 2):[docs/LINE-需求.md](docs/LINE-需求.md)。

---

## 一、首次啟動

### 1. 需求
- Docker Desktop for Windows、PowerShell 5.1+
- port 9090 / 9093 / 9115 / 3030 未被占用(8080、9222 只綁 127.0.0.1)

### 2. 填寫 secrets(全部 gitignored,詳見 [alertmanager/secrets/README.md](alertmanager/secrets/README.md))
用 `set-secret.ps1` 以隱藏輸入寫入,值不會留在指令歷史:
```powershell
.\scripts\set-secret.ps1 telegram_token            # BotFather 給的 bot token
.\scripts\set-secret.ps1 smtp_password             # Gmail 應用程式密碼(Google 帳戶 → 安全性 → 兩步驟驗證 → 應用程式密碼)
.\scripts\set-secret.ps1 incident_log_token -Random
.\scripts\set-secret.ps1 deadman_url               # (選填)healthchecks.io ping URL → 啟用死人開關

Copy-Item .env.example .env   # Grafana 密碼
```

### 3. 建立客戶登錄檔
```powershell
Copy-Item clients\clients.example.yml clients\clients.yml
notepad clients\clients.yml
```
填 `smtp`(Gmail 帳號)、`internal.telegram_chat_id`(內部值班群)、每個客戶的 `tier`、`telegram_chat_id`、`emails`、`domains`。

取得 chat_id:把 bot 加進群組後
```powershell
curl.exe "https://api.telegram.org/bot<TOKEN>/getUpdates"
```
在回應找 `"chat":{"id":-100...}`(群組為負數)。

### 4. 產生設定並啟動
```powershell
.\scripts\gen-config.ps1 -NoReload   # 產生 alertmanager.yml / blackbox.yml / dns、domain targets + lint + promtool/amtool 檢查
docker compose up -d --build
docker compose ps
```

### 5. 驗證
| 服務 | URL | 預期 |
|---|---|---|
| Prometheus | http://localhost:9090/targets | blackbox-http / blackbox-dns / incident-log 等 job 全 UP |
| Alertmanager | http://localhost:9093/#/status | config 已載入;/#/alerts 有 Watchdog(正常) |
| incident-log | http://127.0.0.1:8080/health | `{"ok":true,"clients":[...]}` |
| **管理 UI** | http://127.0.0.1:8080/ui | 測試階段免登入(`UI_AUTH=off`);正式環境改 `on` 後需貼 incident_log_token。功能:客戶與溝通設定(TG / LINE / Email)、HTTP 目標、TCP 埠、網域(DNS 解析 / 註冊到期),每列顯示即時狀態、HTTP 碼、憑證與到期天數,「儲存並套用」會重新產生設定並熱重載 |
| Grafana | http://localhost:3030/d/client-sla | admin / `.env` 密碼。**Client SLA**:客戶 / 等級篩選、目前狀態與 firing 告警、30d/7d/24h 可用率、UP/DOWN 時間軸、事件與 SLA 判定(來自 incident-log)、維護窗口、憑證與網域倒數。另有 Blackbox Overview |

然後做一次端到端告警測試(見「四、告警測試」)。

---

## 二、日常操作(scripts/)

| 指令 | 用途 |
|---|---|
| `.\scripts\set-secret.ps1 <name>` | 隱藏輸入寫入 token / 密碼(`-Random` 產生隨機值) |
| `.\scripts\gen-config.ps1` | 改了 clients.yml 或 targets 後:重新產生設定 + 檢查 + 熱重載 |
| `.\scripts\check-config.ps1` | 只做 promtool / amtool 檢查 |
| `.\scripts\reload.ps1` | 熱重載 Prometheus / Alertmanager / Blackbox |
| `.\scripts\inc.ps1 list [-Client x] [-All]` | 事件列表(預設只列未恢復) |
| `.\scripts\inc.ps1 show <id\|INC-...>` | 事件時間軸、SLA 期限與通知紀錄 |
| `.\scripts\inc.ps1 ack <id> [-Note ...]` | 記錄「已回覆」(SLA 回覆時間) |
| `.\scripts\inc.ps1 handling <id>` | 記錄「開始處理」 |
| `.\scripts\inc.ps1 note / escalate / resolve <id>` | 備註 / 升級 / 手動事件結案 |
| `.\scripts\inc.ps1 manual -Client x -Note "客戶回報..."` | 客戶主動回報(非告警)建檔,同時記 ack |
| `.\scripts\inc.ps1 report -Client x [-Month 2026-08] [-Format md\|html\|json]` | 產出月報 |
| `.\scripts\maint.ps1 -Client x -Duration 2h -Comment "..."` | 維護窗口:靜音該客戶告警並記錄(月報區分計畫性中斷) |
| `.\scripts\maint.ps1 -List` / `-End <id>` | 查看 / 提早結束維護窗口 |
| `.\scripts\verify.ps1 -Client x` | 更新後即時驗證:對該客戶所有目標直接呼叫 blackbox |
| `.\scripts\test-alert.ps1 -Client x [-Remove]` | 端到端告警測試 |

SLA 時間戳的意義(對應合約名詞):**回覆** = `ack`(確認收到並掌握範圍),**處理** = `handling`(開始著手排除)。事件由 Alertmanager 自動建立與結案;人工只需 ack / handling。

---

## 三、新增客戶 / 目標

**建議走管理 UI** http://127.0.0.1:8080/ui :「＋ 新增」客戶 → 填溝通設定(可按「測試」立即送測試訊息)→ 加 HTTP / TCP / 網域 → 「儲存並套用」。UI 寫的是下面同一組檔案,並呼叫同一支產生器;clients.yml 經 UI 儲存後註解會被移除(欄位說明以 clients.example.yml 為準)。

手動方式:

1. `clients/clients.yml` 加一筆(slug、name、tier、hosting、telegram_chat_id、emails、domains)。
2. 建 `prometheus/targets/http/<slug>.yml`(從 `prometheus/targets/_template/http.yml.example` 複製)。
   - 必填 label:`client / project / service / env / tier / hosting`,`client` 需等於檔名、`tier` 需等於 clients.yml(lint 會擋)。
   - `module` 選擇:`http_2xx`(一般)、`http_2xx_html`(HTML 頁,檢查 `</html>` 與錯誤字串)、`http_json_ok`(健康 JSON)、`http_2xx_slow`(Render free 冷啟動,搭配 `cold_start: "true"`)。
   - 選填 label:`interval`(檢查週期 `30s / 1m / 2m / 5m / 15m`,預設 1m)、`paused: "true"`(暫停:不探測、不告警,設定保留)。實作方式是每種週期一個 scrape job 共用同一批檔案,再把 job label 統一為 `blackbox-http` / `blackbox-tcp`,規則與儀表板不受影響。
   - 有 VPS 的客戶另加 `targets/tcp|icmp|node|cadvisor/<slug>.yml`;VPS 端用 `vps/docker-compose.exporters.yml`,建議經 Tailscale 拉取。
3. `.\scripts\gen-config.ps1`(會自動產生 `targets/dns/<slug>.yml`、`targets/domain/<slug>.yml`)。
4. http://localhost:9090/targets 確認 UP,然後 `.\scripts\test-alert.ps1 -Client <slug>` 走一次告警。

### 等級與路由對照
| tier | 客戶收到 | 內部收到 | repeat |
|---|---|---|---|
| `basic` | 不主動通知(月報可見) | 所有告警 | 24h |
| `advanced` | critical → Telegram + Email;TLS/網域到期預告 → Email | 所有告警 | 4h |
| `agent` | 同上,group_wait 10s | 所有告警 | 1h |

`severity` 只表達技術嚴重度(critical / warning / info),**誰收到由 tier 決定**。

---

## 四、告警測試(每個新客戶上線都做一次)
```powershell
.\scripts\test-alert.ps1 -Client wama
```
1. 約 1 分鐘:Prometheus targets 出現 `alert-test` 目標(DOWN)。測試目標固定週期 1m。
2. 約 3 分鐘(3n+1,週期 1m):`HttpStatusError` firing → 內部 TG 收到;若 tier 非 basic,客戶 TG(+Email)也收到。
3. `.\scripts\inc.ps1 list -Client wama` 看到事件;`.\scripts\inc.ps1 ack <id>` → `show` 看 `ack_status: met`。
4. `.\scripts\test-alert.ps1 -Client wama -Remove` → 1–2 分鐘後 RESOLVED,`resolved_at` 填入。

死人開關:`docker compose stop prometheus` 數分鐘後 healthchecks.io 應發通知(需設 `deadman_url`)。

---

## 五、告警規則一覽
| 檔案 | 規則 | 嚴重度 |
|---|---|---|
| http.rules(由 gen-config 產生) | HttpProbeDown(連線層)、HttpStatusError(4xx/5xx)、HttpContentMismatch、TcpProbeDown、TlsCertExpiringCritical(<7d) | critical |
| | HttpSlowResponse(>3s)、HttpSlowResponseColdStart(>10s)、TlsCertExpiringSoon(<14d) | warning |
| dns.rules | DnsLookupFailed(1.1.1.1 與 8.8.8.8 都連續失敗) | critical |
| icmp.rules | IcmpHostDown | critical |
| domain.rules | DomainExpiringCritical(<14d)/ DomainExpiringSoon(<30d)/ DomainWhoisFailed | critical / warning / info |
| node.rules | NodeDown、NodeDiskWillFillIn24h(critical);Disk>85%、Mem>90%、CPU>90%、ContainerRestarting(warning) | |
| meta.rules | Watchdog(死人開關)、BlackboxExporterDown、IncidentLogDown、AlertmanagerNotificationsFailing | |
| sli.rules | recording:`client:availability:ratio_{24h,7d,30d}`、`sli:probe_success:ratio_1h` | |

**異常判定 3n+1**:n 為目標檢查週期秒數,`3n+1` 秒視窗內至少 3 個樣本且全部失敗才告警(用 `max_over_time`/`min_over_time` 加 `count_over_time >= 3`,不用 `for`,長週期不會因樣本過期而重置)。每種週期一組規則,以 `interval` label 對應。單次網路波動不會觸發;偵測延遲約為 3 個週期(1m → 約 3 分鐘,5m → 約 15 分鐘)。

抑制:BlackboxExporterDown 抑全部探測;HttpProbeDown 抑同目標的慢/內容/狀態碼;DnsLookupFailed 抑同網域 HttpProbeDown;主機掛抑同客戶 VPS 服務;critical 抑同目標 warning。

---

## 六、incident-log API(給腳本 / AI Agent)
Base `http://127.0.0.1:8080`,除 `/health` `/metrics` 外皆需 `Authorization: Bearer <incident_log_token>`。

| Method | Path | 說明 |
|---|---|---|
| POST | `/alertmanager` | Alertmanager webhook(自動) |
| GET | `/incidents?client=&open=true&needs_ai=true&from=&to=` | 事件查詢(`needs_ai`:代理人客戶、尚未 AI 回覆、非維護中) |
| GET | `/incidents/{id}` | 時間軸 + SLA 期限 + 通知紀錄 |
| POST | `/ack` `/handling` `/escalate` `/note` `/resolve` | body `{id|ref|fingerprint, actor, note}` |
| POST | `/incidents/manual` | 客戶主動回報建檔 |
| POST | `/incidents/{id}/claim` | AI 領取(5 分鐘原子鎖) |
| POST | `/notify` | 對客戶送信(telegram / email / line),`ack:true` 同時記回覆;AI 不持 token,只能走這裡 |
| POST | `/maintenance` / GET / DELETE `/maintenance/{id}` | 維護窗口(建 Alertmanager silence) |
| GET | `/silences/active?client=` `/alerts/active?client=` | 代查 Alertmanager |
| GET | `/report/monthly?client=&month=YYYY-MM&format=json\|md\|html` | 月報 |
| POST | `/report/monthly/dispatch` | 產生並寄送(Telegram 摘要 + Email 全文) |

---

## 七、檔案結構
```
docker-compose.yml            prometheus / blackbox / domain-exporter / alertmanager / incident-log / grafana / tools(profile)
clients/clients.yml           客戶登錄檔(gitignored)← 單一事實來源
clients/holidays_tw.yml       假日表(基本維運 SLA 營業日)
clients/usage/<slug>-YYYY-MM.yml  月報用量章節(手填,gitignored)
prometheus/prometheus.yml     由 gen-config 產生(tools/templates/prometheus.yml.j2):每種檢查週期一個 blackbox-http/tcp job
prometheus/rules/*.yml        告警與 recording rules
prometheus/targets/<kind>/<slug>.yml  探測目標(dns、domain 由 gen-config 產生)
blackbox/blackbox.yml         由 gen-config 產生(靜態模組 + 每網域 DNS 模組)
alertmanager/alertmanager.yml 由 gen-config 產生(gitignored,含 chat_id / email)
alertmanager/templates/notify.tmpl  Telegram / Email 訊息範本(內部版、客戶版)
alertmanager/secrets/         token / 密碼(gitignored)
incident-log/                 FastAPI 服務(app/main.py 端點、sla.py 期限計算、report.py 月報)
tools/gen_config.py           設定產生器 + targets lint(在 tools 容器執行)
scripts/*.ps1                 日常操作
docs/                         架構設計、LINE 需求
```

---

## 八、已知限制與後續(Phase 2 / 3)
- **主機**:目前 Windows 10 桌機,睡眠 / Windows Update 會中斷監控;請關閉睡眠、Docker 開機自啟,並設 `deadman_url`。中期搬 Linux VPS(整個目錄 + named volumes 匯出即可)。
- **LINE**:介面已預留,Messaging API 設定見 docs/LINE-需求.md。
- **AI Agent 一線回應(代理人)**:incident-log 已提供 `needs_ai` 佇列、`claim`、`/notify(ack)`;dispatcher 與 prompt 為 Phase 2。
- **月報自動寄送**:`POST /report/monthly/dispatch` 已可用,排程(每月 1 號)交給 hermes cron 或工作排程器為 Phase 3。
- **Grafana**:Client SLA 儀表板透過 Infinity 外掛讀 incident-log(`GF_INSTALL_PLUGINS`,首次啟動需網路;token 由 `$__file{/run/secrets/incident_log_token}` 帶入)。若事件表空白,先確認 Grafana 容器能連 `incident-log:8080` 且 secrets 目錄有掛載。
- **可用率扣除維護窗口**:月報目前列出維護窗口並把窗口內事件標為計畫性,尚未從可用率數字中扣除。
- 通知送達證據:Alertmanager 發出的 Telegram / Email 只記 `dispatched_by_alertmanager`;incident-log 自己發的(`/notify`、LINE)才有實際送達狀態。
