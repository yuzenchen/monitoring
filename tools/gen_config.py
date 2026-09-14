#!/usr/bin/env python3
"""依 clients/clients.yml 產生:
  - alertmanager/alertmanager.yml        (路由 + 每客戶 receiver;機密全部用 *_file 引用)
  - blackbox/blackbox.yml                (靜態模組 + 每網域 DNS 模組)
  - prometheus/targets/dns/<slug>.yml、prometheus/targets/domain/<slug>.yml
並對 prometheus/targets 做 lint(client / tier 與 clients.yml 一致)。

用法:docker compose run --rm tools tools/gen_config.py [--check-only]
"""
import os
import re
import sys
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(os.environ.get("WORK_ROOT", "/work"))
CLIENTS = ROOT / "clients" / "clients.yml"
SECRETS = ROOT / "alertmanager" / "secrets"
TARGETS = ROOT / "prometheus" / "targets"
TEMPLATES = ROOT / "tools" / "templates"

VALID_TIERS = {"basic", "advanced", "agent"}
VALID_HOSTING = {"paas", "vps", "shared"}
REQUIRED_LABELS = {"client", "project", "service", "env", "tier", "hosting"}
SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")

# HTTP / TCP 目標可用的檢查週期(label interval);預設 1m。30s 的 timeout 較短,不適合冷啟動模組。
INTERVALS = ["30s", "1m", "2m", "5m", "15m"]
DEFAULT_INTERVAL = "1m"
HTTP_TIMEOUTS = {"30s": "25s", "1m": "50s", "2m": "50s", "5m": "50s", "15m": "50s"}
TCP_TIMEOUTS = {"30s": "10s", "1m": "10s", "2m": "10s", "5m": "10s", "15m": "10s"}
INTERVAL_SECONDS = {"30s": 30, "1m": 60, "2m": 120, "5m": 300, "15m": 900}

GENERATED_HEADER = "# 本檔由 tools/gen_config.py 依 clients/clients.yml 產生 — 請勿手改,改 clients.yml 後重跑 scripts/gen-config.ps1\n"


def die(msg: str) -> None:
    print(f"[gen-config] ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def warn(msg: str) -> None:
    print(f"[gen-config] WARN: {msg}", file=sys.stderr)


def secret_present(name: str) -> bool:
    p = SECRETS / name
    return p.is_file() and p.read_text(encoding="utf-8-sig").strip() != ""


def load_clients() -> dict:
    if not CLIENTS.is_file():
        die(f"{CLIENTS} 不存在,請複製 clients/clients.example.yml 後填寫")
    cfg = yaml.safe_load(CLIENTS.read_text(encoding="utf-8-sig")) or {}
    clients = cfg.get("clients") or []
    if not clients:
        die("clients.yml 沒有任何 clients")
    seen = set()
    for c in clients:
        slug = c.get("slug")
        if not slug or not SLUG_RE.match(slug):
            die(f"slug 不合法:{slug!r}(小寫英數與 -,2~31 字)")
        if slug in seen:
            die(f"slug 重複:{slug}")
        seen.add(slug)
        if c.get("tier") not in VALID_TIERS:
            die(f"{slug}: tier 必須是 {sorted(VALID_TIERS)}")
        if c.get("hosting") not in VALID_HOSTING:
            die(f"{slug}: hosting 必須是 {sorted(VALID_HOSTING)}")
        c.setdefault("project", slug)
        c.setdefault("emails", [])
        c.setdefault("domains", [])
        if c["tier"] in ("agent", "advanced") and not c.get("telegram_chat_id") and not c["emails"]:
            warn(f"{slug}: tier={c['tier']} 但沒有 telegram_chat_id 也沒有 emails,客戶不會收到任何通知")
        for d in c["domains"]:
            if not d.get("name"):
                die(f"{slug}: domains 每筆需有 name")
            d["key"] = re.sub(r"[^a-z0-9]", "_", d["name"].lower())
            d.setdefault("expect", [])
            d.setdefault("skip_whois", False)
            d.setdefault("project", c["project"])
    internal = cfg.get("internal") or {}
    if not internal.get("telegram_chat_id") and not internal.get("emails"):
        die("internal 需至少一個 telegram_chat_id 或 emails")
    cfg["clients"] = clients
    cfg["internal"] = internal
    return cfg


def jinja_env() -> Environment:
    # 用 [[ ]] / [% %] 避免與 Go template 的 {{ }} 衝突
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        variable_start_string="[[",
        variable_end_string="]]",
        block_start_string="[%",
        block_end_string="%]",
        comment_start_string="[#",
        comment_end_string="#]",
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )


def normalize_smtp(smtp: dict) -> dict:
    """組出 From 標頭:有 display_name 就是「名稱 <位址>」。
    Gmail 只在位址等於登入帳號或已在「以其他地址寄信」驗證過的別名時才保留該位址,否則會改寫成登入帳號;
    顯示名稱與 Reply-To 一律保留。"""
    s = dict(smtp)
    addr = (s.get("from") or s.get("username") or "").strip()
    name = (s.get("display_name") or "").strip().replace('"', "")
    s["from"] = addr
    s["from_header"] = f'{name} <{addr}>' if name else addr
    s["reply_to"] = (s.get("reply_to") or "").strip() or None
    if s["from_header"].count("'"):
        die("smtp display_name / from 不可包含單引號")
    return s


def render_alertmanager(cfg: dict, env: Environment) -> str:
    have_smtp = bool(cfg.get("smtp")) and secret_present("smtp_password")
    if cfg.get("smtp") and not have_smtp:
        warn("clients.yml 有 smtp 設定但 alertmanager/secrets/smtp_password 不存在,Email 通知停用")
    if not secret_present("telegram_token"):
        warn("alertmanager/secrets/telegram_token 不存在或為空,Telegram 通知會失敗")
    if not secret_present("incident_log_token"):
        die("alertmanager/secrets/incident_log_token 不存在(見 alertmanager/secrets/README.md)")
    ctx = {
        "smtp": normalize_smtp(cfg.get("smtp")) if have_smtp else None,
        "internal": cfg["internal"],
        "clients": cfg["clients"],
        "deadman": secret_present("deadman_url"),
    }
    return GENERATED_HEADER + env.get_template("alertmanager.yml.j2").render(**ctx)


def render_prometheus(env: Environment) -> str:
    return ("# 本檔由 tools/gen_config.py 產生(tools/templates/prometheus.yml.j2)— 請改範本後重跑 scripts/gen-config.ps1\n"
            + env.get_template("prometheus.yml.j2").render(
        intervals=INTERVALS, default_interval=DEFAULT_INTERVAL, http_timeouts=HTTP_TIMEOUTS, tcp_timeouts=TCP_TIMEOUTS))


def render_probe_rules(env: Environment) -> str:
    """HTTP / TCP 告警規則:3n+1 視窗,每種週期一組。"""
    return ("# 本檔由 tools/gen_config.py 產生(tools/templates/probe.rules.yml.j2)— 請改範本後重跑 scripts/gen-config.ps1\n"
            + env.get_template("probe.rules.yml.j2").render(
                intervals=INTERVALS,
                label={iv: ("" if iv == DEFAULT_INTERVAL else iv) for iv in INTERVALS},
                win={iv: f"[{3 * INTERVAL_SECONDS[iv] + 1}s]" for iv in INTERVALS}))   # 3n+1 秒的 range selector


def render_blackbox(cfg: dict, env: Environment) -> str:
    domains = []
    keys = set()
    for c in cfg["clients"]:
        for d in c["domains"]:
            if d["key"] in keys:
                continue
            keys.add(d["key"])
            domains.append(d)
    return GENERATED_HEADER + env.get_template("blackbox.yml.j2").render(domains=domains)


def write_if_changed(path: Path, content: str, check_only: bool) -> bool:
    old = path.read_text(encoding="utf-8") if path.is_file() else None
    if old == content:
        return False
    if check_only:
        print(f"[gen-config] (check-only) 會更新 {path.relative_to(ROOT)}")
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    print(f"[gen-config] 已寫入 {path.relative_to(ROOT)}")
    return True


def render_domain_targets(c: dict, check_only: bool) -> None:
    slug = c["slug"]
    base_labels = {"client": slug, "tier": c["tier"], "env": "prod", "hosting": c["hosting"]}
    dns_entries, whois_entries = [], []
    for d in c["domains"]:
        dns_entries.append({
            "targets": ["1.1.1.1", "8.8.8.8"],
            "labels": {**base_labels, "project": d["project"], "service": "dns",
                       "domain": d["name"], "module": f"dns_{d['key']}"},
        })
        if not d["skip_whois"]:
            whois_entries.append({
                "targets": [d["name"]],
                "labels": {**base_labels, "project": d["project"], "service": "domain", "domain": d["name"]},
            })
    for kind, entries in (("dns", dns_entries), ("domain", whois_entries)):
        path = TARGETS / kind / f"{slug}.yml"
        if entries:
            content = GENERATED_HEADER + yaml.safe_dump(entries, allow_unicode=True, sort_keys=False)
            write_if_changed(path, content, check_only)
        elif path.is_file():
            if check_only:
                print(f"[gen-config] (check-only) 會刪除 {path.relative_to(ROOT)}")
            else:
                path.unlink()
                print(f"[gen-config] 已刪除 {path.relative_to(ROOT)}(clients.yml 已無對應網域)")


def lint_targets(cfg: dict) -> int:
    errors = 0
    by_slug = {c["slug"]: c for c in cfg["clients"]}
    seen_clients = set()
    for path in sorted(TARGETS.glob("*/*.yml")):
        if path.parent.name.startswith("_"):
            continue
        rel = path.relative_to(ROOT)
        try:
            entries = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or []
        except yaml.YAMLError as e:
            print(f"[lint] {rel}: YAML 解析失敗 {e}")
            errors += 1
            continue
        for i, entry in enumerate(entries):
            labels = entry.get("labels") or {}
            missing = REQUIRED_LABELS - labels.keys()
            if missing:
                print(f"[lint] {rel}#{i}: 缺少 label {sorted(missing)}")
                errors += 1
            client = labels.get("client")
            file_client = path.name.split(".")[0]   # wama.yml / wama.test.yml -> wama
            if client != file_client:
                print(f"[lint] {rel}#{i}: client label '{client}' 與檔名 '{path.name}' 不一致(檔名需為 <client>.yml 或 <client>.<備註>.yml)")
                errors += 1
            c = by_slug.get(client)
            if c is None:
                print(f"[lint] {rel}#{i}: client '{client}' 不在 clients.yml")
                errors += 1
            else:
                seen_clients.add(client)
                if labels.get("tier") != c["tier"]:
                    print(f"[lint] {rel}#{i}: tier '{labels.get('tier')}' 與 clients.yml 的 '{c['tier']}' 不一致(路由會錯)")
                    errors += 1
            if labels.get("tier") not in VALID_TIERS:
                errors += 1
                print(f"[lint] {rel}#{i}: tier 值不合法 {labels.get('tier')!r}")
            iv = labels.get("interval")
            if iv is not None and str(iv) not in INTERVALS:
                print(f"[lint] {rel}#{i}: interval {iv!r} 不在允許值 {INTERVALS}")
                errors += 1
            if "paused" in labels and str(labels["paused"]).lower() not in ("true", "false"):
                print(f"[lint] {rel}#{i}: paused 需為 \"true\" / \"false\"")
                errors += 1
            if not entry.get("targets"):
                print(f"[lint] {rel}#{i}: targets 為空")
                errors += 1
    for slug in by_slug:
        if slug not in seen_clients:
            warn(f"clients.yml 的 {slug} 在 prometheus/targets/ 沒有任何目標")
    return errors


def main() -> None:
    check_only = "--check-only" in sys.argv
    cfg = load_clients()
    env = jinja_env()
    write_if_changed(ROOT / "alertmanager" / "alertmanager.yml", render_alertmanager(cfg, env), check_only)
    write_if_changed(ROOT / "blackbox" / "blackbox.yml", render_blackbox(cfg, env), check_only)
    write_if_changed(ROOT / "prometheus" / "prometheus.yml", render_prometheus(env), check_only)
    write_if_changed(ROOT / "prometheus" / "rules" / "http.rules.yml", render_probe_rules(env), check_only)
    for c in cfg["clients"]:
        render_domain_targets(c, check_only)
    errors = lint_targets(cfg)
    if errors:
        die(f"targets lint 發現 {errors} 個問題")
    print("[gen-config] 完成,lint 通過")


if __name__ == "__main__":
    main()
