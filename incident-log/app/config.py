"""環境設定與 clients.yml 讀取(依 mtime 自動重讀)。"""
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import yaml

DB_PATH = os.environ.get("DB_PATH", "/data/incidents.db")
CLIENTS_FILE = Path(os.environ.get("CLIENTS_FILE", "/clients/clients.yml"))
HOLIDAYS_FILE = Path(os.environ.get("HOLIDAYS_FILE", "/clients/holidays_tw.yml"))
USAGE_DIR = Path(os.environ.get("USAGE_DIR", "/clients/usage"))
SECRETS_DIR = Path(os.environ.get("SECRETS_DIR", "/run/secrets"))
PROM_URL = os.environ.get("PROM_URL", "http://prometheus:9090").rstrip("/")
AM_URL = os.environ.get("AM_URL", "http://alertmanager:9093").rstrip("/")
BLACKBOX_URL = os.environ.get("BLACKBOX_URL", "http://blackbox:9115").rstrip("/")
TZ = ZoneInfo(os.environ.get("TZ", "Asia/Taipei"))

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

DEFAULT_SLA = {
    "agent": {"ack": 300, "handling": 3600},
    "advanced": {"ack": 7200, "handling": 14400},
    "basic": {"ack": "1d", "handling": "3d"},
}
DEFAULT_BUSINESS_HOURS = {"tz": "Asia/Taipei", "start": "09:00", "end": "18:00", "weekdays": [1, 2, 3, 4, 5]}


def read_secret(name: str) -> Optional[str]:
    p = SECRETS_DIR / name
    if not p.is_file():
        return None
    v = p.read_text(encoding="utf-8-sig").strip()
    return v or None


def parse_sla_value(v: Any) -> dict:
    """300 -> 秒;'1d' -> 營業日;'2h' -> 秒。"""
    if isinstance(v, (int, float)):
        return {"kind": "seconds", "value": int(v)}
    m = re.fullmatch(r"\s*(\d+)\s*([smhd])\s*", str(v))
    if not m:
        raise ValueError(f"SLA 值格式錯誤:{v!r}")
    n, unit = int(m.group(1)), m.group(2)
    if unit == "d":
        return {"kind": "business_days", "value": n}
    return {"kind": "seconds", "value": n * {"s": 1, "m": 60, "h": 3600}[unit]}


class _Cached:
    def __init__(self, path: Path):
        self.path = path
        self._mtime: float = -1
        self._data: Any = None

    def get(self) -> Any:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            self._data, self._mtime = None, -1
            return None
        if mtime != self._mtime:
            self._data = yaml.safe_load(self.path.read_text(encoding="utf-8-sig")) or {}
            self._mtime = mtime
        return self._data


class Registry:
    def __init__(self):
        self._clients = _Cached(CLIENTS_FILE)
        self._holidays = _Cached(HOLIDAYS_FILE)

    @property
    def raw(self) -> dict:
        return self._clients.get() or {}

    def clients(self) -> list[dict]:
        return list(self.raw.get("clients") or [])

    def client(self, slug: str) -> Optional[dict]:
        for c in self.clients():
            if c.get("slug") == slug:
                return c
        return None

    def client_name(self, slug: str) -> str:
        c = self.client(slug)
        return (c or {}).get("name") or slug

    def internal(self) -> dict:
        return self.raw.get("internal") or {}

    def smtp(self) -> Optional[dict]:
        s = self.raw.get("smtp")
        if s and read_secret("smtp_password"):
            return s
        return None

    def sla(self, tier: str) -> dict:
        cfg = {**DEFAULT_SLA, **(self.raw.get("sla") or {})}
        t = cfg.get(tier) or DEFAULT_SLA["basic"]
        return {"ack": parse_sla_value(t["ack"]), "handling": parse_sla_value(t["handling"])}

    def business_hours(self) -> dict:
        return {**DEFAULT_BUSINESS_HOURS, **(self.raw.get("business_hours") or {})}

    def holidays(self) -> tuple[set[date], set[date]]:
        h = self._holidays.get() or {}
        return (
            {d if isinstance(d, date) else date.fromisoformat(str(d)) for d in (h.get("holidays") or [])},
            {d if isinstance(d, date) else date.fromisoformat(str(d)) for d in (h.get("workdays") or [])},
        )


registry = Registry()
