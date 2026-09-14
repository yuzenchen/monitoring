"""SLA 期限與達成判定。所有 datetime 皆為 aware(UTC 儲存,台北顯示)。"""
from datetime import datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from .config import registry


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def _is_business_day(d, weekdays, holidays, workdays) -> bool:
    if d in workdays:
        return True
    if d in holidays:
        return False
    return d.isoweekday() in weekdays


def business_deadline(fired_at: datetime, days: int) -> datetime:
    """'N 個營業日內' = 從受理日(若在營業時間外則為下一營業日)起算第 N 個營業日的下班時間。"""
    bh = registry.business_hours()
    tz = ZoneInfo(bh["tz"])
    start, end = _hm(bh["start"]), _hm(bh["end"])
    weekdays = set(bh["weekdays"])
    holidays, workdays = registry.holidays()

    local = fired_at.astimezone(tz)
    d = local.date()
    # 當天是營業日且尚未下班 → 當天算第 1 個營業日;否則從下一個營業日起算
    if not (_is_business_day(d, weekdays, holidays, workdays) and local.time() < end):
        d += timedelta(days=1)
        while not _is_business_day(d, weekdays, holidays, workdays):
            d += timedelta(days=1)
    remaining = days - 1
    while remaining > 0:
        d += timedelta(days=1)
        if _is_business_day(d, weekdays, holidays, workdays):
            remaining -= 1
    return datetime.combine(d, end, tzinfo=tz).astimezone(timezone.utc)


def deadline(fired_at: datetime, target: dict) -> datetime:
    if target["kind"] == "seconds":
        return fired_at + timedelta(seconds=target["value"])
    return business_deadline(fired_at, target["value"])


def status(actual: Optional[datetime], due: datetime, now: datetime) -> str:
    if actual is not None:
        return "met" if actual <= due else "missed"
    return "pending" if now <= due else "overdue"


def evaluate(incident: dict, now: Optional[datetime] = None) -> dict:
    """回傳 ack / handling 的期限與狀態。incident 欄位為 ISO 字串或 datetime。"""
    now = now or datetime.now(timezone.utc)
    fired = _dt(incident["fired_at"])
    targets = registry.sla(incident.get("tier") or "basic")
    ack_due = deadline(fired, targets["ack"])
    handling_due = deadline(fired, targets["handling"])
    acked = _dt(incident.get("acked_at"))
    handling = _dt(incident.get("handling_at"))
    resolved = _dt(incident.get("resolved_at"))
    # 事件在期限內就自行恢復且從未 ack:視為 met(不需要回覆)還是 missed?合約要求「回覆」,故仍以 ack 判定;
    # 但若恢復時間早於期限且無 ack,標為 "auto_resolved" 供人工判讀。
    ack_status = status(acked, ack_due, now)
    handling_status = status(handling, handling_due, now)
    if resolved is not None:
        if acked is None and resolved <= ack_due:
            ack_status = "auto_resolved"
        if handling is None and resolved <= handling_due:
            handling_status = "auto_resolved"
    return {
        "ack_due": ack_due,
        "ack_status": ack_status,
        "ack_seconds": (acked - fired).total_seconds() if acked else None,
        "handling_due": handling_due,
        "handling_status": handling_status,
        "handling_seconds": (handling - fired).total_seconds() if handling else None,
        "duration_seconds": (resolved - fired).total_seconds() if resolved else None,
    }


def _dt(v) -> Optional[datetime]:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    s = str(v).replace("Z", "+00:00")
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
