# 維運監控系統

外部黑箱監控:Prometheus + Blackbox Exporter + Alertmanager + Grafana,docker-compose 一鍵啟動。
首批監控目標為 wama-house(前台 GitHub Pages + 後台 Render),告警走 Telegram(LINE 預留)。

## 一、首次啟動 (15 分鐘)

### 1. 安裝需求
- Docker Desktop for Windows(已啟動)
- 確認 9090 / 9093 / 9115 / 3030 port 沒被占用 (Grafana 用 3030 避開 wama-house dev server)

### 2. 設定 Telegram bot
1. 打開 Telegram,搜尋 `@BotFather`,輸入 `/newbot`,依指示取得 **bot token**(`123456789:AA...` 格式)。
2. 把 bot 加到你要收告警的群組(或直接跟 bot 私訊一句「hi」)。
3. 取得 **chat_id**:
   ```powershell
   # 把 <TOKEN> 換成上一步的 token
   curl.exe "https://api.telegram.org/bot<TOKEN>/getUpdates"
   ```
   回應 JSON 裡找 `"chat":{"id":...}`,複製數字(群組是負數,個人是正數)。

### 3. 寫入 secrets
```powershell
# Token 寫到專屬檔案 (gitignored)
Set-Content -Path .\alertmanager\secrets\telegram_token -Value '123456789:AAxxxxx' -NoNewline -Encoding utf8

# 編輯 alertmanager/alertmanager.yml,把 chat_id: 0 換成你的 chat_id
notepad .\alertmanager\alertmanager.yml

# 複製環境變數範本,改 Grafana 密碼
Copy-Item .env.example .env
notepad .env
```

### 4. 啟動
```powershell
docker compose up -d
docker compose ps
```

### 5. 驗證
| 服務 | URL | 預期看到 |
|---|---|---|
| Prometheus | http://localhost:9090/targets | 兩個 wama-house target 是綠色 UP |
| Blackbox | http://localhost:9115 | Probe 紀錄列表 |
| Alertmanager | http://localhost:9093 | Status 頁顯示 config 已載入 |
| Grafana | http://localhost:3030 | admin / `.env` 設的密碼,「Monitoring」folder 下有 *Blackbox Overview* 儀表板 |

---

## 二、新增監控目標

### 加新專案 HTTP 目標
1. 複製 `prometheus/targets/wama-house-http.yml` → `prometheus/targets/<新專案名>-http.yml`
2. 編輯內容(替換 URL 與 labels):
   ```yaml
   - targets:
       - https://api.example.com/health
     labels:
       project: example         # 必填:Grafana 變數會用
       service: api             # 必填:web / api / payment / ...
       env: prod                # prod / staging / dev
       team: backend            # 告警路由用 (目前所有 team 都走 Telegram)
   ```
3. 熱重載 Prometheus(無需重啟容器):
   ```powershell
   Invoke-WebRequest -Method POST http://localhost:9090/-/reload
   ```
4. 開 http://localhost:9090/targets 確認新 target 出現。

### 加 TCP/Port 監控
建 `prometheus/targets/<專案>-tcp.yml`:
```yaml
- targets:
    - my.server.com:5432
  labels:
    project: example
    service: postgres
    env: prod
    team: infra
```
熱重載即可,`blackbox-tcp` job 會自動接管。

---

## 三、告警測試 (端到端驗證)

```powershell
# 1. 加一個必死目標
@"
- targets:
    - https://petsnack-backend.onrender.com/__force_404_test__
  labels:
    project: wama-house
    service: api-test
    env: prod
    team: backend
"@ | Set-Content -Encoding utf8 .\prometheus\targets\zz-test-http.yml

# 2. 重載
Invoke-WebRequest -Method POST http://localhost:9090/-/reload

# 3. 等 ~3 分鐘後,Telegram 應收到 [FIRING] HttpProbeDown 訊息

# 4. 移除測試檔 → 重載 → 收到 [RESOLVED]
Remove-Item .\prometheus\targets\zz-test-http.yml
Invoke-WebRequest -Method POST http://localhost:9090/-/reload
```

---

## 四、常用操作

```powershell
# 查 log
docker compose logs -f prometheus
docker compose logs -f alertmanager

# 重啟單一服務
docker compose restart alertmanager

# 重載設定 (不重啟)
Invoke-WebRequest -Method POST http://localhost:9090/-/reload    # Prometheus
Invoke-WebRequest -Method POST http://localhost:9093/-/reload    # Alertmanager

# 完全停止 (保留資料)
docker compose down

# 連同資料一起清除
docker compose down -v
```

---

## 五、檔案結構

```
monitoring/
├── docker-compose.yml
├── .env / .env.example                          # Grafana admin 密碼
├── prometheus/
│   ├── prometheus.yml                           # 主設定 (file_sd + relabel)
│   ├── rules/http.rules.yml                     # 告警規則
│   └── targets/                                 # ⭐ 新增專案就丟在這
│       └── wama-house-http.yml
├── blackbox/blackbox.yml                        # 探測模組 (http_2xx / tcp_connect / icmp)
├── alertmanager/
│   ├── alertmanager.yml                         # 路由 + Telegram receiver
│   └── secrets/telegram_token                   # ⚠️ gitignored
└── grafana/provisioning/                        # 自動載入 datasource + dashboard
    ├── datasources/prometheus.yml
    └── dashboards/
        ├── dashboards.yml
        └── blackbox-overview.json
```

---

## 六、之後要加的東西

- LINE 通知:`alertmanager/alertmanager.yml` 已預留 `line-webhook` receiver,屆時取消註解 + 串 LINE Messaging API bridge 即可。
- TCP 監控:加 `targets/*-tcp.yml`,job `blackbox-tcp` 自動生效。
- Render free tier 暖機:可加 cron 容器每 5 分鐘 curl `/health`,避免冷啟動誤觸 `HttpSlowResponse`。
- 對外狀態頁:Gatus 或 Cachet,讀同一份 targets。
- 系統層監控:Node Exporter / cAdvisor,加進 `prometheus.yml` 即可。
