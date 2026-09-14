"""客戶月報:可用率(Prometheus)+ 事件與 SLA(SQLite)+ 憑證/網域 + 用量(手填)。"""
import calendar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import yaml
from jinja2 import Environment, FileSystemLoader

from . import db, prom, sla
from .config import TEMPLATES_DIR, TZ, USAGE_DIR, registry

_env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=False, trim_blocks=True, lstrip_blocks=True)


def _fmt_dt(v: Any, fmt: str = "%m-%d %H:%M") -> str:
    d = sla._dt(v)
    return d.astimezone(TZ).strftime(fmt) if d else "-"


def _fmt_dur(seconds: Optional[float]) -> str:
    if seconds is None:
        return "-"
    s = int(seconds)
    if s < 60:
        return f"{s} 秒"
    if s < 3600:
        return f"{s // 60} 分"
    if s < 86400:
        return f"{s // 3600} 時 {s % 3600 // 60} 分"
    return f"{s // 86400} 天 {s % 86400 // 3600} 時"


def _pct(v: Optional[float]) -> str:
    return "-" if v is None else f"{v * 100:.3f}%"


_env.filters.update({"dt": _fmt_dt, "dur": _fmt_dur, "pct": _pct})

STATUS_ZH = {"met": "達成", "missed": "未達成", "pending": "進行中", "overdue": "逾期", "auto_resolved": "期限內自動恢復"}


def month_bounds(month: str) -> tuple[datetime, datetime]:
    y, m = (int(x) for x in month.split("-"))
    start = datetime(y, m, 1, tzinfo=TZ)
    end = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=TZ)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def previous_month(now: Optional[datetime] = None) -> str:
    now = (now or datetime.now(timezone.utc)).astimezone(TZ)
    first = now.replace(day=1)
    prev = first - timedelta(days=1)
    return prev.strftime("%Y-%m")


def build(client: str, month: str) -> dict:
    c = registry.client(client)
    if not c:
        raise KeyError(f"未知客戶 {client}")
    start, end = month_bounds(month)
    now = datetime.now(timezone.utc)
    end_eff = min(end, now)
    window = max(int((end_eff - start).total_seconds()), 60)
    at = int(end_eff.timestamp())
    sel = f'client="{client}",job="blackbox-http",env="prod"'

    def q(expr: str):
        try:
            return prom.scalar_by(expr)
        except Exception as e:  # Prometheus 不可用時報表仍要能產出
            return [({"error": str(e)}, float("nan"))]

    per_target = [
        {"project": m.get("project"), "service": m.get("service"), "instance": m.get("instance"), "availability": v}
        for m, v in q(f"avg by (project, service, instance) (avg_over_time(probe_success{{{sel}}}[{window}s] @ {at}))")
    ]
    overall = q(f"avg(avg_over_time(probe_success{{{sel}}}[{window}s] @ {at}))")
    overall_v = overall[0][1] if overall and overall[0][1] == overall[0][1] else None

    certs = [{"instance": m.get("instance"), "days": v}
             for m, v in q(f'min by (instance) ((probe_ssl_earliest_cert_expiry{{client="{client}"}} - time()) / 86400)')]
    domains = [{"instance": m.get("instance"), "days": v}
               for m, v in q(f'domain_expiry_days{{client="{client}"}}')]

    with db.connect() as con:
        rows = con.execute(
            "SELECT * FROM incidents WHERE client=? AND fired_at>=? AND fired_at<? ORDER BY fired_at",
            (client, start.isoformat(), end.isoformat()),
        ).fetchall()
        maint = [dict(r) for r in con.execute(
            "SELECT * FROM maintenance_windows WHERE client=? AND starts_at<? AND ends_at>=? ORDER BY starts_at",
            (client, end.isoformat(), start.isoformat()),
        ).fetchall()]

    incidents = []
    counts = {"ack": {}, "handling": {}}
    for r in rows:
        inc = dict(r)
        ev = sla.evaluate(inc, now)
        inc.update(ev)
        inc["ack_status_zh"] = STATUS_ZH.get(ev["ack_status"], ev["ack_status"])
        inc["handling_status_zh"] = STATUS_ZH.get(ev["handling_status"], ev["handling_status"])
        for k in ("ack", "handling"):
            counts[k][ev[f"{k}_status"]] = counts[k].get(ev[f"{k}_status"], 0) + 1
        incidents.append(inc)

    def compliance(cnt: dict) -> Optional[float]:
        met, missed = cnt.get("met", 0) + cnt.get("auto_resolved", 0), cnt.get("missed", 0) + cnt.get("overdue", 0)
        return None if met + missed == 0 else met / (met + missed)

    unplanned = [i for i in incidents if not i.get("in_maintenance")]
    downtime = sum((i.get("duration_seconds") or 0) for i in unplanned if i.get("severity") == "critical")

    usage_file = USAGE_DIR / f"{client}-{month}.yml"
    usage = None
    if usage_file.is_file():
        usage = yaml.safe_load(usage_file.read_text(encoding="utf-8-sig")) or {}

    targets = registry.sla(c["tier"])
    return {
        "client": c, "month": month, "generated_at": now, "period_start": start, "period_end": end_eff,
        "partial": end_eff < end,
        "availability": overall_v, "per_target": per_target,
        "incidents": incidents, "incident_count": len(incidents), "unplanned_count": len(unplanned),
        "downtime_seconds": downtime,
        "sla": {"ack": compliance(counts["ack"]), "handling": compliance(counts["handling"]), "counts": counts,
                "targets": {"ack": _target_zh(targets["ack"]), "handling": _target_zh(targets["handling"])}},
        "maintenance": maint, "certs": certs, "domains": domains, "usage": usage,
        "usage_missing": usage is None,
    }


def _target_zh(t: dict) -> str:
    if t["kind"] == "business_days":
        return f"{t['value']} 個營業日內"
    return _fmt_dur(t["value"]) + "內"


def render(data: dict, fmt: str) -> str:
    return _env.get_template(f"report.{fmt}.j2").render(**data)
