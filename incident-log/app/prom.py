"""Prometheus / Alertmanager API 客戶端(同步 httpx,呼叫量極低)。"""
from datetime import datetime
from typing import Any, Optional

import httpx

from .config import AM_URL, PROM_URL


def query(expr: str, at: Optional[datetime] = None) -> list[dict]:
    params: dict[str, Any] = {"query": expr}
    if at is not None:
        params["time"] = at.timestamp()
    r = httpx.get(f"{PROM_URL}/api/v1/query", params=params, timeout=30)
    r.raise_for_status()
    data = r.json()
    if data.get("status") != "success":
        raise RuntimeError(f"Prometheus 查詢失敗:{data}")
    return data["data"]["result"]


def scalar_by(expr: str, at: Optional[datetime] = None) -> list[tuple[dict, float]]:
    return [(r["metric"], float(r["value"][1])) for r in query(expr, at)]


def active_silences(client: Optional[str] = None) -> list[dict]:
    r = httpx.get(f"{AM_URL}/api/v2/silences", timeout=15)
    r.raise_for_status()
    out = []
    for s in r.json():
        if s.get("status", {}).get("state") != "active":
            continue
        if client and not any(m.get("name") == "client" and m.get("value") == client for m in s.get("matchers", [])):
            continue
        out.append(s)
    return out


def create_silence(client: str, starts_at: datetime, ends_at: datetime, comment: str, created_by: str) -> str:
    body = {
        "matchers": [{"name": "client", "value": client, "isRegex": False, "isEqual": True}],
        "startsAt": starts_at.isoformat(),
        "endsAt": ends_at.isoformat(),
        "createdBy": created_by,
        "comment": comment,
    }
    r = httpx.post(f"{AM_URL}/api/v2/silences", json=body, timeout=15)
    r.raise_for_status()
    return r.json()["silenceID"]


def expire_silence(silence_id: str) -> None:
    r = httpx.delete(f"{AM_URL}/api/v2/silence/{silence_id}", timeout=15)
    if r.status_code not in (200, 404):
        r.raise_for_status()


def active_alerts(client: Optional[str] = None) -> list[dict]:
    params = {"active": "true", "silenced": "false", "inhibited": "false"}
    if client:
        params["filter"] = f'client="{client}"'
    r = httpx.get(f"{AM_URL}/api/v2/alerts", params=params, timeout=15)
    r.raise_for_status()
    return r.json()
