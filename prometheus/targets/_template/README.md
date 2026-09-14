# targets 目錄結構

Prometheus file_sd 的萬用字元只能放在最後一段路徑,因此採「每種探測一個目錄、每客戶一個檔」:

```
prometheus/targets/
  http/<client>.yml       blackbox-http   網站 / API 健康 URL(手動維護)
  tcp/<client>.yml        blackbox-tcp    host:port(手動)
  icmp/<client>.yml       blackbox-icmp   僅 VPS IP(手動)
  node/<client>.yml       node            VPS node_exporter(手動)
  cadvisor/<client>.yml   cadvisor        VPS cAdvisor(手動)
  dns/<client>.yml        blackbox-dns    由 gen-config 依 clients.yml domains 產生,勿手改
  domain/<client>.yml     domain-expiry   由 gen-config 產生,勿手改
```

規則:
- 檔名必須是 `<client>.yml` 或 `<client>.<備註>.yml`(例如 `wama.test.yml`),lint 會檢查 `client` label 與檔名一致。
- 每個 entry 必填 label:`client / project / service / env / tier / hosting`;`tier` 必須與 clients.yml 一致(決定路由)。
- 本目錄的 `.example` 檔不會被載入,複製到對應目錄後去掉 `.example`。
