"""監控目標與客戶設定管理 API(給 /ui 用)。

直接讀寫 repo 內的檔案(容器以 /work 掛載 repo 根目錄):
  clients/clients.yml                 客戶 / 等級 / 通知管道 / 網域
  prometheus/targets/http/<slug>.yml  HTTP 目標
  prometheus/targets/tcp/<slug>.yml   TCP 目標
套用時呼叫 tools/gen_config.py(同一支產生器)並熱重載 Prometheus / Blackbox / Alertmanager。
注意:以 PyYAML 回寫 clients.yml 會移除註解;說明文件以 clients/clients.example.yml 為準。
"""
import contextlib
import html
import io
import os
import re
import sys
from pathlib import Path
from typing import Optional

import httpx
import yaml
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import notify, prom
from .config import AM_URL, BLACKBOX_URL, PROM_URL, read_secret, registry

WORK_ROOT = Path(os.environ.get("WORK_ROOT", "/work"))
CLIENTS_FILE = WORK_ROOT / "clients" / "clients.yml"
TARGETS = WORK_ROOT / "prometheus" / "targets"
SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
HTTP_MODULES = ["http_2xx", "http_2xx_html", "http_json_ok", "http_2xx_slow"]
INTERVALS = ["30s", "1m", "2m", "5m", "15m"]
DEFAULT_INTERVAL = "1m"
TIERS = ["basic", "advanced", "agent"]
HOSTINGS = ["paas", "vps", "shared"]

router = APIRouter(prefix="/manage", tags=["manage"])


def _auth_dep():
    """UI_AUTH=off 時(測試階段)管理 API 不驗證;正式環境設 UI_AUTH=on 需 Bearer token。
    只影響 /manage/*;Alertmanager webhook 與其他 API 仍需 token。"""
    if os.environ.get("UI_AUTH", "on").lower() in ("off", "0", "false"):
        return lambda: None
    from .main import auth  # 延遲匯入避免循環
    return auth


# --------------------------------------------------------------------------- 檔案存取
def _load_clients_file() -> dict:
    if not CLIENTS_FILE.is_file():
        raise HTTPException(500, f"{CLIENTS_FILE} 不存在")
    return yaml.safe_load(CLIENTS_FILE.read_text(encoding="utf-8-sig")) or {}


def _save_clients_file(cfg: dict) -> None:
    header = ("# 由管理 UI(incident-log /ui)寫入;註解會被移除,欄位說明見 clients.example.yml。\n"
              "# 修改後需套用(UI 的「套用」或 scripts\\gen-config.ps1)。\n")
    CLIENTS_FILE.write_text(header + yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, width=120),
                            encoding="utf-8", newline="\n")


def _find(cfg: dict, slug: str) -> dict:
    for c in cfg.get("clients") or []:
        if c.get("slug") == slug:
            return c
    raise HTTPException(404, f"未知客戶 {slug}")


def _targets_path(kind: str, slug: str) -> Path:
    return TARGETS / kind / f"{slug}.yml"


def _read_targets(kind: str, slug: str) -> list[dict]:
    p = _targets_path(kind, slug)
    if not p.is_file():
        return []
    return yaml.safe_load(p.read_text(encoding="utf-8-sig")) or []


def _write_targets(kind: str, slug: str, entries: list[dict]) -> None:
    p = _targets_path(kind, slug)
    if not entries:
        if p.is_file():
            p.unlink()
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    header = f"# 客戶 {slug} {kind.upper()} 探測目標 — 由管理 UI 寫入(也可手改,檔名 = client slug)\n"
    p.write_text(header + yaml.safe_dump(entries, allow_unicode=True, sort_keys=False), encoding="utf-8", newline="\n")


# --------------------------------------------------------------------------- 模型
class Channels(BaseModel):
    telegram_chat_id: Optional[int] = None
    emails: list[str] = []
    line_id: Optional[str] = None       # LINE 群組 C... / 使用者 U...(Phase 2)


class ClientInfo(BaseModel):
    slug: str
    name: str
    project: Optional[str] = None
    tier: str = "advanced"
    hosting: str = "paas"
    notes: str = ""
    channels: Channels = Channels()


class HttpTarget(BaseModel):
    url: str
    service: str = "web"
    module: str = "http_2xx"
    env: str = "prod"
    cold_start: bool = False
    enabled: bool = True
    interval: str = DEFAULT_INTERVAL


class TcpTarget(BaseModel):
    address: str            # host:port
    service: str = "tcp"
    env: str = "prod"
    enabled: bool = True
    interval: str = DEFAULT_INTERVAL


class DomainItem(BaseModel):
    name: str
    check_dns: bool = True
    check_whois: bool = True
    expect: list[str] = []


class ListBody(BaseModel):
    items: list = Field(default_factory=list)


class Settings(BaseModel):
    smtp_smarthost: str = "smtp.gmail.com:587"
    smtp_from: str = ""            # 收件人看到的寄件位址(Gmail 需為登入帳號或已驗證別名)
    smtp_display_name: str = ""    # 收件人看到的寄件者名稱,Gmail 不會改寫
    smtp_reply_to: str = ""        # 客戶按「回覆」時寄到這裡,不需驗證
    smtp_username: str = ""
    internal_telegram_chat_id: Optional[int] = None
    internal_emails: list[str] = []


# --------------------------------------------------------------------------- 讀取
def _client_view(c: dict) -> dict:
    line = c.get("line") or {}
    return {
        "slug": c["slug"], "name": c.get("name", c["slug"]), "project": c.get("project", c["slug"]),
        "tier": c.get("tier"), "hosting": c.get("hosting"), "notes": c.get("notes", ""),
        "channels": {"telegram_chat_id": c.get("telegram_chat_id"), "emails": c.get("emails") or [],
                     "line_id": line.get("id") if isinstance(line, dict) else None},
    }


@router.get("/overview", dependencies=[Depends(_auth_dep())])
def overview() -> dict:
    cfg = _load_clients_file()
    out = []
    for c in cfg.get("clients") or []:
        v = _client_view(c)
        v["counts"] = {"http": len(_read_targets("http", c["slug"])), "tcp": len(_read_targets("tcp", c["slug"])),
                       "domains": len(c.get("domains") or [])}
        out.append(v)
    return {
        "clients": out,
        "secrets": {"telegram_token": bool(read_secret("telegram_token")), "smtp_password": bool(read_secret("smtp_password")),
                    "line_channel_token": bool(read_secret("line_channel_token"))},
        "options": {"tiers": TIERS, "hostings": HOSTINGS, "http_modules": HTTP_MODULES, "intervals": INTERVALS, "default_interval": DEFAULT_INTERVAL},
    }


@router.get("/settings", dependencies=[Depends(_auth_dep())])
def get_settings() -> dict:
    cfg = _load_clients_file()
    smtp, internal = cfg.get("smtp") or {}, cfg.get("internal") or {}
    return {"smtp_smarthost": smtp.get("smarthost", "smtp.gmail.com:587"), "smtp_from": smtp.get("from", ""),
            "smtp_display_name": smtp.get("display_name", ""), "smtp_reply_to": smtp.get("reply_to", ""),
            "smtp_username": smtp.get("username", ""), "internal_telegram_chat_id": internal.get("telegram_chat_id"),
            "internal_emails": internal.get("emails") or []}


@router.put("/settings", dependencies=[Depends(_auth_dep())])
def put_settings(s: Settings) -> dict:
    cfg = _load_clients_file()
    if s.smtp_username:
        cfg["smtp"] = {"smarthost": s.smtp_smarthost, "from": s.smtp_from or s.smtp_username,
                       "display_name": s.smtp_display_name, "reply_to": s.smtp_reply_to, "username": s.smtp_username}
    else:
        cfg.pop("smtp", None)
    internal = cfg.setdefault("internal", {})
    internal["name"] = internal.get("name", "內部值班")
    internal["telegram_chat_id"] = s.internal_telegram_chat_id
    internal["emails"] = s.internal_emails
    _save_clients_file(cfg)
    return {"ok": True}


@router.get("/clients/{slug}", dependencies=[Depends(_auth_dep())])
def get_client(slug: str) -> dict:
    cfg = _load_clients_file()
    c = _find(cfg, slug)
    http_items = []
    for e in _read_targets("http", slug):
        lb = e.get("labels") or {}
        for url in e.get("targets") or []:
            http_items.append({"url": url, "service": lb.get("service", "web"), "module": lb.get("module", "http_2xx"),
                               "env": lb.get("env", "prod"), "cold_start": str(lb.get("cold_start", "")).lower() == "true",
                               "enabled": str(lb.get("paused", "")).lower() != "true", "interval": str(lb.get("interval", DEFAULT_INTERVAL))})
    tcp_items = []
    for e in _read_targets("tcp", slug):
        lb = e.get("labels") or {}
        for addr in e.get("targets") or []:
            tcp_items.append({"address": addr, "service": lb.get("service", "tcp"), "env": lb.get("env", "prod"),
                              "enabled": str(lb.get("paused", "")).lower() != "true", "interval": str(lb.get("interval", DEFAULT_INTERVAL))})
    domains = [{"name": d["name"], "check_dns": True, "check_whois": not d.get("skip_whois", False),
                "expect": d.get("expect") or []} for d in (c.get("domains") or [])]
    return {"client": _client_view(c), "http": http_items, "tcp": tcp_items, "domains": domains}


# --------------------------------------------------------------------------- 寫入
@router.post("/clients", dependencies=[Depends(_auth_dep())])
def create_client(info: ClientInfo) -> dict:
    if not SLUG_RE.match(info.slug):
        raise HTTPException(400, "slug 需為小寫英數與 -,2~31 字,字母開頭")
    cfg = _load_clients_file()
    if any(c.get("slug") == info.slug for c in cfg.get("clients") or []):
        raise HTTPException(409, "slug 已存在")
    cfg.setdefault("clients", []).append(_to_yaml_client(info, {}))
    _save_clients_file(cfg)
    return {"ok": True}


@router.put("/clients/{slug}", dependencies=[Depends(_auth_dep())])
def update_client(slug: str, info: ClientInfo) -> dict:
    cfg = _load_clients_file()
    c = _find(cfg, slug)
    old_tier = c.get("tier")
    c.update(_to_yaml_client(info, c))
    _save_clients_file(cfg)
    # tier 變更需同步 targets 的 tier label(lint 會檢查一致)
    if info.tier != old_tier:
        for kind in ("http", "tcp", "icmp", "node", "cadvisor"):
            entries = _read_targets(kind, slug)
            for e in entries:
                (e.setdefault("labels", {}))["tier"] = info.tier
            if entries:
                _write_targets(kind, slug, entries)
    return {"ok": True}


def _to_yaml_client(info: ClientInfo, existing: dict) -> dict:
    if info.tier not in TIERS or info.hosting not in HOSTINGS:
        raise HTTPException(400, "tier / hosting 值不合法")
    out = dict(existing)
    out.update({"slug": info.slug, "name": info.name, "project": info.project or info.slug, "tier": info.tier,
                "hosting": info.hosting, "telegram_chat_id": info.channels.telegram_chat_id,
                "emails": [e.strip() for e in info.channels.emails if e.strip()],
                "line": {"type": "group" if info.channels.line_id.startswith("C") else "user", "id": info.channels.line_id}
                if info.channels.line_id else None,
                "notes": info.notes})
    out.setdefault("domains", existing.get("domains") or [])
    return out


@router.delete("/clients/{slug}", dependencies=[Depends(_auth_dep())])
def delete_client(slug: str) -> dict:
    cfg = _load_clients_file()
    _find(cfg, slug)
    cfg["clients"] = [c for c in cfg["clients"] if c.get("slug") != slug]
    _save_clients_file(cfg)
    for kind in ("http", "tcp", "icmp", "node", "cadvisor", "dns", "domain"):
        p = _targets_path(kind, slug)
        if p.is_file():
            p.unlink()
    return {"ok": True}


def _apply_schedule(labels: dict, enabled: bool, interval: str) -> None:
    if interval not in INTERVALS:
        raise HTTPException(400, f"檢查週期不合法:{interval}(可用 {INTERVALS})")
    if interval != DEFAULT_INTERVAL:
        labels["interval"] = interval
    if not enabled:
        labels["paused"] = "true"


def _base_labels(c: dict) -> dict:
    return {"client": c["slug"], "project": c.get("project", c["slug"]), "tier": c["tier"], "hosting": c.get("hosting", "paas")}


@router.put("/clients/{slug}/http", dependencies=[Depends(_auth_dep())])
def put_http(slug: str, body: ListBody) -> dict:
    cfg = _load_clients_file()
    c = _find(cfg, slug)
    entries = []
    for raw in body.items:
        t = HttpTarget(**raw)
        url = t.url.strip()
        if not re.match(r"^https?://", url):
            raise HTTPException(400, f"URL 需以 http(s):// 開頭:{url}")
        if t.module not in HTTP_MODULES:
            raise HTTPException(400, f"module 不合法:{t.module}")
        labels = {**_base_labels(c), "service": t.service.strip() or "web", "env": t.env or "prod", "module": t.module}
        host = re.sub(r"^https?://", "", url).split("/")[0].split(":")[0]
        labels["domain"] = host
        if t.cold_start:
            labels["cold_start"] = "true"
        _apply_schedule(labels, t.enabled, t.interval)
        entries.append({"targets": [url], "labels": labels})
    _write_targets("http", slug, entries)
    return {"ok": True, "count": len(entries)}


@router.put("/clients/{slug}/tcp", dependencies=[Depends(_auth_dep())])
def put_tcp(slug: str, body: ListBody) -> dict:
    cfg = _load_clients_file()
    c = _find(cfg, slug)
    entries = []
    for raw in body.items:
        t = TcpTarget(**raw)
        addr = t.address.strip()
        if not re.match(r"^[A-Za-z0-9.\-\[\]:]+:\d{1,5}$", addr):
            raise HTTPException(400, f"TCP 目標需為 host:port:{addr}")
        labels = {**_base_labels(c), "service": t.service.strip() or "tcp", "env": t.env or "prod"}
        _apply_schedule(labels, t.enabled, t.interval)
        entries.append({"targets": [addr], "labels": labels})
    _write_targets("tcp", slug, entries)
    return {"ok": True, "count": len(entries)}


@router.put("/clients/{slug}/domains", dependencies=[Depends(_auth_dep())])
def put_domains(slug: str, body: ListBody) -> dict:
    cfg = _load_clients_file()
    c = _find(cfg, slug)
    domains = []
    for raw in body.items:
        d = DomainItem(**raw)
        name = d.name.strip().lower().rstrip(".")
        if not re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", name):
            raise HTTPException(400, f"網域格式錯誤:{name}")
        if not d.check_dns and not d.check_whois:
            continue  # 兩項都不勾 = 不監控
        item = {"name": name}
        if not d.check_whois:
            item["skip_whois"] = True
        if d.expect:
            item["expect"] = [ip.strip() for ip in d.expect if ip.strip()]
        domains.append(item)
    c["domains"] = domains
    _save_clients_file(cfg)
    return {"ok": True, "count": len(domains)}


# --------------------------------------------------------------------------- 套用(產生 + 重載)
@router.post("/apply", dependencies=[Depends(_auth_dep())])
def apply() -> dict:
    log = io.StringIO()
    ok = True
    sys.path.insert(0, str(WORK_ROOT / "tools"))
    try:
        import importlib
        gen = importlib.import_module("gen_config")
        importlib.reload(gen)
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            try:
                gen.main()
            except SystemExit as e:
                ok = (e.code in (0, None))
    except Exception as e:  # noqa: BLE001
        ok = False
        log.write(f"gen_config 執行失敗:{e!r}\n")
    reloads = {}
    if ok:
        for name, url in (("prometheus", PROM_URL), ("blackbox", BLACKBOX_URL), ("alertmanager", AM_URL)):
            try:
                r = httpx.post(f"{url}/-/reload", timeout=30)
                reloads[name] = "ok" if r.status_code in (200, 202) else f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code not in (200, 202):
                    ok = False
            except Exception as e:  # noqa: BLE001
                reloads[name] = f"failed: {e}"
                ok = False
    return {"ok": ok, "log": log.getvalue(), "reloads": reloads}


# --------------------------------------------------------------------------- 即時狀態
@router.get("/clients/{slug}/status", dependencies=[Depends(_auth_dep())])
def status(slug: str) -> dict:
    def q(expr):
        try:
            return prom.scalar_by(expr)
        except Exception:
            return []
    sel = f'client="{slug}"'
    http = {}
    for m, v in q(f'probe_success{{job="blackbox-http",{sel}}}'):
        http.setdefault(m["instance"], {})["up"] = v == 1
    for m, v in q(f'probe_http_status_code{{job="blackbox-http",{sel}}}'):
        http.setdefault(m["instance"], {})["code"] = int(v)
    for m, v in q(f'probe_duration_seconds{{job="blackbox-http",{sel}}}'):
        http.setdefault(m["instance"], {})["seconds"] = round(v, 2)
    for m, v in q(f'(probe_ssl_earliest_cert_expiry{{job="blackbox-http",{sel}}} - time()) / 86400'):
        http.setdefault(m["instance"], {})["cert_days"] = int(v)
    tcp = {m["instance"]: {"up": v == 1} for m, v in q(f'probe_success{{job="blackbox-tcp",{sel}}}')}
    dns = {}
    for m, v in q(f'probe_success{{job="blackbox-dns",{sel}}}'):
        dns.setdefault(m["instance"], {})[m.get("resolver", "?")] = v == 1
    whois = {}
    for m, v in q(f'domain_expiry_days{{{sel}}}'):
        whois.setdefault(m["instance"], {})["days"] = int(v)
    for m, v in q(f'domain_probe_success{{{sel}}}'):
        whois.setdefault(m["instance"], {})["ok"] = v == 1
    firing = {}
    for m, _ in q(f'ALERTS{{alertstate="firing",{sel}}}'):
        firing.setdefault(m.get("instance", ""), []).append(m.get("alertname"))
    return {"http": http, "tcp": tcp, "dns": dns, "whois": whois, "firing": firing}


# --------------------------------------------------------------------------- 通知測試
def _friendly_error(channel: str, e: Exception) -> str:
    """把底層錯誤翻成可行動的中文說明。"""
    import smtplib
    raw = str(e)
    if isinstance(e, notify.NotifyError):
        if "line_not_configured" in raw:
            return "LINE 尚未啟用(需 Channel access token 與群組 ID,見 docs/LINE-需求.md)"
        if "Telegram" in raw:
            if "chat not found" in raw:
                return "找不到這個 chat_id。請確認數字正確,且 bot 已加入該群組或你曾私訊過 bot"
            if "bot was blocked" in raw or "bot was kicked" in raw:
                return "bot 已被封鎖或被移出群組,請重新加入"
            if "Unauthorized" in raw or "404" in raw:
                return "bot token 無效。請執行 scripts\\set-secret.ps1 telegram_token 重新設定"
            if "not enough rights" in raw:
                return "bot 在該群組沒有發言權限,請調整群組設定"
        return raw
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return "Gmail 拒絕登入。請確認已開啟兩步驟驗證,且填的是 16 碼「應用程式密碼」而非登入密碼"
    if isinstance(e, smtplib.SMTPSenderRefused):
        return f"寄件位址被拒:{raw[:160]}。Gmail 只接受登入帳號本身或已驗證的別名"
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return f"收件位址被拒,請確認信箱是否正確:{raw[:160]}"
    if isinstance(e, (TimeoutError, OSError)) and not isinstance(e, smtplib.SMTPException):
        return f"無法連線到 SMTP 主機,請確認主機:埠與網路:{raw[:160]}"
    if isinstance(e, smtplib.SMTPException):
        return f"SMTP 錯誤:{raw[:200]}"
    return f"{type(e).__name__}: {raw[:200]}"


@router.post("/clients/{slug}/test-notify", dependencies=[Depends(_auth_dep())])
def test_notify(slug: str, channel: str = "telegram") -> dict:
    import time
    cfg = _load_clients_file()          # 直接讀檔,確保拿到剛存檔的設定
    c = _find(cfg, slug)
    smtp = cfg.get("smtp") or {}
    text = (f"【測試訊息】{c.get('name', slug)} 的監控通知管道設定完成,"
            f"之後異常與恢復通知會送到這裡。")
    started = time.monotonic()
    target = ""
    try:
        if channel == "telegram":
            target = str(c.get("telegram_chat_id") or "")
            if not target:
                raise notify.NotifyError("尚未填寫 Telegram chat_id")
            notify.telegram_send(target, html.escape(text))
        elif channel == "email":
            target = ", ".join(c.get("emails") or [])
            if not target:
                raise notify.NotifyError("尚未填寫 Email")
            if not read_secret("smtp_password"):
                raise notify.NotifyError("尚未設定 Gmail 應用程式密碼,請執行 scripts\\set-secret.ps1 smtp_password")
            if not smtp.get("username"):
                raise notify.NotifyError("系統設定的 SMTP 登入帳號是空的")
            if "you@gmail.com" in (smtp.get("username") or ""):
                raise notify.NotifyError("SMTP 登入帳號還是範例值 you@gmail.com,請到系統設定填入真實 Gmail")
            notify.email_send(c["emails"], f"【測試】維運監控通知 - {c.get('name', slug)}",
                              f"<p>{html.escape(text)}</p>", text)
        elif channel == "line":
            target = str((c.get("line") or {}).get("id") or "")
            notify.line_push(c.get("line"), text)
        else:
            raise HTTPException(400, "channel 需為 telegram / email / line")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "channel": channel, "target": target, "error": _friendly_error(channel, e),
                "elapsed_ms": int((time.monotonic() - started) * 1000)}
    sender = ""
    if channel == "email":
        name, addr = (smtp.get("display_name") or "").strip(), (smtp.get("from") or smtp.get("username") or "")
        sender = f"{name} <{addr}>" if name else addr
    return {"ok": True, "channel": channel, "target": target, "sender": sender,
            "elapsed_ms": int((time.monotonic() - started) * 1000)}
