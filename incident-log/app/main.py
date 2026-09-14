"""incident-log:SLA 事件紀錄、通知中繼、月報。

所有端點(除 /health /metrics)需 `Authorization: Bearer <alertmanager/secrets/incident_log_token>`。
"""
import html
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import db, notify, prom, report, sla
from .config import TZ, read_secret, registry

app = FastAPI(title="incident-log", version="0.2.0", docs_url=None, redoc_url=None)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@app.on_event("startup")
def _startup() -> None:
    db.init()
    from .manage import router as manage_router
    app.include_router(manage_router)


@app.get("/ui", include_in_schema=False)
@app.get("/", include_in_schema=False)
def ui_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "ui.html")


def auth(authorization: Optional[str] = Header(default=None)) -> None:
    token = read_secret("incident_log_token")
    if not token:
        raise HTTPException(503, "incident_log_token 未設定")
    if authorization != f"Bearer {token}":
        raise HTTPException(401, "unauthorized")


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _local(v) -> str:
    d = sla._dt(v)
    return d.astimezone(TZ).strftime("%Y-%m-%d %H:%M") if d else "-"


def _with_sla(inc: dict) -> dict:
    out = dict(inc)
    ev = sla.evaluate(inc)
    out.update({k: (_iso(v) if isinstance(v, datetime) else v) for k, v in ev.items()})
    return out


def _in_maintenance(client: str) -> bool:
    try:
        return bool(prom.active_silences(client))
    except Exception:
        return False


# --------------------------------------------------------------------------- health / metrics
@app.get("/health")
def health() -> dict:
    return {"ok": True, "clients": [c["slug"] for c in registry.clients()]}


@app.get("/metrics")
def metrics() -> Response:
    lines = [
        "# HELP incident_log_open_incidents 未恢復事件數",
        "# TYPE incident_log_open_incidents gauge",
        "# HELP incident_log_ack_overdue 已逾回覆期限且未回覆的事件數",
        "# TYPE incident_log_ack_overdue gauge",
        "# HELP incident_log_needs_ai 等待 AI 一線回應的事件數",
        "# TYPE incident_log_needs_ai gauge",
    ]
    now = _now()
    with db.connect() as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM incidents WHERE resolved_at IS NULL")]
    agg: dict[tuple[str, str], list[int]] = {}
    needs_ai = 0
    for r in rows:
        key = (r["client"], r["tier"])
        a = agg.setdefault(key, [0, 0])
        a[0] += 1
        if sla.evaluate(r, now)["ack_status"] == "overdue":
            a[1] += 1
        if _needs_ai(r, now):
            needs_ai += 1
    for (client, tier), (open_n, overdue_n) in sorted(agg.items()):
        lines.append(f'incident_log_open_incidents{{client="{client}",tier="{tier}"}} {open_n}')
        lines.append(f'incident_log_ack_overdue{{client="{client}",tier="{tier}"}} {overdue_n}')
    lines.append(f"incident_log_needs_ai {needs_ai}")
    return Response("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


def _needs_ai(r: dict, now: datetime) -> bool:
    if r["tier"] != "agent" or r.get("resolved_at") or r.get("ai_first_reply_at") or r.get("in_maintenance"):
        return False
    claimed = sla._dt(r.get("ai_claimed_at"))
    return claimed is None or (now - claimed) > timedelta(minutes=5)


# --------------------------------------------------------------------------- Alertmanager webhook
@app.post("/alertmanager", dependencies=[Depends(auth)])
def alertmanager_webhook(payload: dict) -> dict:
    created = renotified = resolved = ignored = 0
    for a in payload.get("alerts", []):
        labels = a.get("labels", {})
        ann = a.get("annotations", {})
        if labels.get("alertname") == "Watchdog":
            ignored += 1
            continue
        fp = a.get("fingerprint")
        client = labels.get("client") or "_monitoring"
        tier = labels.get("tier") or ("internal" if client == "_monitoring" else "basic")
        starts = sla._dt(a.get("startsAt")) or _now()
        summary = ann.get("summary") or labels.get("alertname")
        with db.tx() as con:
            open_inc = con.execute(
                "SELECT * FROM incidents WHERE fingerprint=? AND resolved_at IS NULL", (fp,)).fetchone()
            if a.get("status") == "firing":
                if open_inc:
                    db.add_event(con, open_inc["id"], "renotified")
                    renotified += 1
                    continue
                ref = db.next_ref(con, starts.astimezone(TZ))
                cur = con.execute(
                    """INSERT INTO incidents(ref, fingerprint, source, client, project, service, tier, alertname, severity,
                       instance, summary, fired_at, first_notified_at, in_maintenance, labels_json, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (ref, fp, "alertmanager", client, labels.get("project"), labels.get("service"), tier,
                     labels.get("alertname"), labels.get("severity"), labels.get("instance"), summary,
                     _iso(starts), db.now_iso(), int(_in_maintenance(client)), _json(labels), db.now_iso()),
                )
                db.add_event(con, cur.lastrowid, "fired", note=summary, at=_iso(starts))
                db.add_notification(con, cur.lastrowid, "alertmanager", payload.get("receiver"), "dispatched_by_alertmanager")
                created += 1
            else:  # resolved
                ends = sla._dt(a.get("endsAt")) or _now()
                if open_inc:
                    con.execute("UPDATE incidents SET resolved_at=? WHERE id=?", (_iso(ends), open_inc["id"]))
                    db.add_event(con, open_inc["id"], "resolved", at=_iso(ends))
                    resolved += 1
                else:
                    # incident-log 當時不在線:補一筆已結案紀錄,月報才完整
                    ref = db.next_ref(con, starts.astimezone(TZ))
                    cur = con.execute(
                        """INSERT INTO incidents(ref, fingerprint, source, client, project, service, tier, alertname, severity,
                           instance, summary, fired_at, resolved_at, in_maintenance, labels_json, created_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (ref, fp, "alertmanager", client, labels.get("project"), labels.get("service"), tier,
                         labels.get("alertname"), labels.get("severity"), labels.get("instance"), summary,
                         _iso(starts), _iso(ends), 0, _json(labels), db.now_iso()),
                    )
                    db.add_event(con, cur.lastrowid, "fired", note=summary + "(事後補登)", at=_iso(starts))
                    db.add_event(con, cur.lastrowid, "resolved", at=_iso(ends))
                    created += 1
    return {"created": created, "renotified": renotified, "resolved": resolved, "ignored": ignored}


def _json(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


# --------------------------------------------------------------------------- 事件時間軸
class RefBody(BaseModel):
    id: Optional[int] = None
    ref: Optional[str] = None
    fingerprint: Optional[str] = None
    actor: str = "human"
    note: Optional[str] = None
    at: Optional[datetime] = None


def _locate(con, body: RefBody) -> dict:
    inc = db.find_incident(con, body.id, body.ref, body.fingerprint)
    if not inc:
        raise HTTPException(404, "incident not found")
    return inc


def _mark(kind: str, body: RefBody, column: str, actor_column: Optional[str]) -> dict:
    at = _iso(body.at) if body.at else db.now_iso()
    with db.tx() as con:
        inc = _locate(con, body)
        if inc.get(column):
            db.add_event(con, inc["id"], "note", body.actor, f"重複 {kind}(已於 {inc[column]} 記錄)")
        else:
            sets = f"{column}=?" + (f", {actor_column}=?" if actor_column else "")
            params = [at] + ([body.actor] if actor_column else []) + [inc["id"]]
            con.execute(f"UPDATE incidents SET {sets} WHERE id=?", params)
            db.add_event(con, inc["id"], kind, body.actor, body.note, at=at)
        out = db.find_incident(con, inc["id"])
    return _with_sla(out)


@app.post("/ack", dependencies=[Depends(auth)])
def ack(body: RefBody) -> dict:
    return _mark("acked", body, "acked_at", "ack_actor")


@app.post("/handling", dependencies=[Depends(auth)])
def handling(body: RefBody) -> dict:
    return _mark("handling", body, "handling_at", "handling_actor")


@app.post("/escalate", dependencies=[Depends(auth)])
def escalate(body: RefBody) -> dict:
    return _mark("escalated", body, "escalated_at", None)


@app.post("/note", dependencies=[Depends(auth)])
def note(body: RefBody) -> dict:
    with db.tx() as con:
        inc = _locate(con, body)
        db.add_event(con, inc["id"], "note", body.actor, body.note)
    return {"ok": True, "id": inc["id"]}


class ResolveBody(RefBody):
    pass


@app.post("/resolve", dependencies=[Depends(auth)])
def resolve(body: ResolveBody) -> dict:
    """手動事件(客戶回報)結案;Alertmanager 事件由 resolved 通知自動結案。"""
    return _mark("resolved", body, "resolved_at", None)


class ManualBody(BaseModel):
    client: str
    summary: str
    source: str = "manual"           # telegram / line / email / manual
    service: Optional[str] = None
    severity: str = "critical"
    reported_at: Optional[datetime] = None
    actor: Optional[str] = None       # 收件者(ai / human:<name>);有給就同時記 ack
    note: Optional[str] = None


@app.post("/incidents/manual", dependencies=[Depends(auth)])
def manual_incident(body: ManualBody) -> dict:
    c = registry.client(body.client)
    if not c:
        raise HTTPException(404, f"未知客戶 {body.client}")
    fired = body.reported_at or _now()
    with db.tx() as con:
        ref = db.next_ref(con, fired.astimezone(TZ))
        cur = con.execute(
            """INSERT INTO incidents(ref, fingerprint, source, client, project, service, tier, alertname, severity,
               summary, fired_at, acked_at, ack_actor, in_maintenance, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ref, f"manual:{uuid.uuid4().hex}", body.source, body.client, c.get("project", body.client), body.service,
             c["tier"], "ClientReported", body.severity, body.summary, _iso(fired),
             db.now_iso() if body.actor else None, body.actor, int(_in_maintenance(body.client)), db.now_iso()),
        )
        db.add_event(con, cur.lastrowid, "fired", body.actor, body.summary, at=_iso(fired))
        if body.actor:
            db.add_event(con, cur.lastrowid, "acked", body.actor, body.note)
        out = db.find_incident(con, cur.lastrowid)
    return _with_sla(out)


class ClaimBody(BaseModel):
    actor: str = "ai"


@app.post("/incidents/{incident_id}/claim", dependencies=[Depends(auth)])
def claim(incident_id: int, body: ClaimBody) -> dict:
    """AI 領取事件(原子):5 分鐘內只有一個 worker 能拿到。"""
    now = _now()
    stale = _iso(now - timedelta(minutes=5))
    with db.tx() as con:
        cur = con.execute(
            "UPDATE incidents SET ai_claimed_at=? WHERE id=? AND resolved_at IS NULL AND ai_first_reply_at IS NULL "
            "AND (ai_claimed_at IS NULL OR ai_claimed_at < ?)",
            (_iso(now), incident_id, stale),
        )
        if cur.rowcount == 0:
            raise HTTPException(409, "already claimed / replied / resolved")
        db.add_event(con, incident_id, "ai_claimed", body.actor)
        out = db.find_incident(con, incident_id)
    return _with_sla(out)


@app.get("/incidents", dependencies=[Depends(auth)])
def list_incidents(
    client: Optional[str] = None,
    from_: Optional[datetime] = Query(default=None, alias="from"),
    to: Optional[datetime] = None,
    open: Optional[bool] = None,
    needs_ai: bool = False,
    limit: int = 200,
) -> dict:
    where, params = [], []
    # client 支援 Grafana 變數格式:單一值、a|b|c(多選)、.* 或 $__all(全部)
    if client and client not in (".*", "$__all", "All"):
        slugs = [s for s in client.split("|") if s]
        where.append("client IN (" + ",".join("?" * len(slugs)) + ")"); params.extend(slugs)
    if from_:
        where.append("fired_at>=?"); params.append(_iso(from_))
    if to:
        where.append("fired_at<?"); params.append(_iso(to))
    if open is True:
        where.append("resolved_at IS NULL")
    elif open is False:
        where.append("resolved_at IS NOT NULL")
    if needs_ai:
        where.append("tier='agent' AND resolved_at IS NULL AND ai_first_reply_at IS NULL AND in_maintenance=0")
    sql = "SELECT * FROM incidents" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY fired_at DESC LIMIT ?"
    params.append(limit)
    now = _now()
    with db.connect() as con:
        rows = [dict(r) for r in con.execute(sql, params)]
    if needs_ai:
        rows = [r for r in rows if _needs_ai(r, now)]
    return {"items": [_with_sla(r) for r in rows]}


@app.get("/incidents/{incident_id}", dependencies=[Depends(auth)])
def get_incident(incident_id: int) -> dict:
    with db.connect() as con:
        inc = db.find_incident(con, incident_id)
        if not inc:
            raise HTTPException(404, "not found")
        events = [dict(r) for r in con.execute(
            "SELECT at, kind, actor, note FROM incident_events WHERE incident_id=? ORDER BY at, id", (incident_id,))]
        notes = [dict(r) for r in con.execute(
            "SELECT channel, target, sent_at, status, error FROM notifications WHERE incident_id=? ORDER BY sent_at", (incident_id,))]
    out = _with_sla(inc)
    out["events"], out["notifications"] = events, notes
    out["client_name"] = registry.client_name(inc["client"])
    return out


# --------------------------------------------------------------------------- 通知
class NotifyBody(BaseModel):
    client: str
    text: str
    channels: list[str] = ["telegram"]
    incident_id: Optional[int] = None
    ref: Optional[str] = None
    ack: bool = False                 # 成功送出後同時記錄 ack(AI 一線回覆用)
    actor: str = "ai"
    parse_mode: str = "HTML"
    subject: Optional[str] = None     # email 用


@app.post("/notify", dependencies=[Depends(auth)])
def send_notify(body: NotifyBody) -> dict:
    """統一對客戶送信口(AI / 腳本用)。AI 不持有任何 token,只能經此發言。"""
    c = registry.client(body.client)
    if not c:
        raise HTTPException(404, f"未知客戶 {body.client}")
    with db.connect() as con:
        inc = db.find_incident(con, body.incident_id, body.ref) if (body.incident_id or body.ref) else None
    inc_id = inc["id"] if inc else None
    results = {}
    for ch in body.channels:
        target, status, err = None, "sent", None
        try:
            if ch == "telegram":
                target = str(c.get("telegram_chat_id") or "")
                if not target:
                    raise notify.NotifyError("客戶未設定 telegram_chat_id")
                notify.telegram_send(target, body.text, body.parse_mode)
            elif ch == "email":
                target = ", ".join(c.get("emails") or [])
                if not target:
                    raise notify.NotifyError("客戶未設定 emails")
                subj = body.subject or f"【監控通知】{c.get('name', body.client)}"
                notify.email_send(c["emails"], subj, "<pre style='font-family:sans-serif;white-space:pre-wrap'>"
                                  + html.escape(body.text) + "</pre>", body.text)
            elif ch == "line":
                target = str((c.get("line") or {}).get("id", ""))
                notify.line_push(c.get("line"), body.text)
            else:
                raise notify.NotifyError(f"未知通道 {ch}")
        except notify.NotifyError as e:
            status, err = ("skipped" if "not_configured" in str(e) else "failed"), str(e)
        except Exception as e:  # noqa: BLE001
            status, err = "failed", repr(e)
        results[ch] = {"status": status, "error": err}
        with db.tx() as con:
            db.add_notification(con, inc_id, ch, target, status, err)
    sent_any = any(r["status"] == "sent" for r in results.values())
    if sent_any and inc_id:
        with db.tx() as con:
            now = db.now_iso()
            if body.actor == "ai":
                con.execute("UPDATE incidents SET ai_first_reply_at=COALESCE(ai_first_reply_at, ?) WHERE id=?", (now, inc_id))
            if body.ack:
                con.execute("UPDATE incidents SET acked_at=COALESCE(acked_at, ?), ack_actor=COALESCE(ack_actor, ?) WHERE id=?",
                            (now, body.actor, inc_id))
                db.add_event(con, inc_id, "acked", body.actor, "經 /notify 對客戶回覆")
            db.add_event(con, inc_id, "notified", body.actor, f"channels={','.join(body.channels)}")
    return {"sent": sent_any, "results": results, "incident_id": inc_id}


@app.post("/line/push", dependencies=[Depends(auth)])
def line_relay(payload: dict) -> dict:
    """Alertmanager webhook → LINE 中繼。Phase 2 才會設定 line_channel_token;現在只記錄 skipped。"""
    out = []
    for a in payload.get("alerts", []):
        labels = a.get("labels", {})
        client = labels.get("client")
        c = registry.client(client) if client else None
        text = _line_text(a)
        status, err = "sent", None
        try:
            notify.line_push((c or {}).get("line"), text)
        except notify.NotifyError as e:
            status, err = ("skipped" if "not_configured" in str(e) else "failed"), str(e)
        with db.tx() as con:
            inc = db.find_incident(con, fingerprint=a.get("fingerprint"))
            db.add_notification(con, inc["id"] if inc else None, "line", str((c or {}).get("line") or ""), status, err)
        out.append({"fingerprint": a.get("fingerprint"), "status": status, "error": err})
    return {"results": out}


def _line_text(a: dict) -> str:
    labels, ann = a.get("labels", {}), a.get("annotations", {})
    if a.get("status") == "firing":
        return (f"【監控通知|偵測到異常】{labels.get('project')}\n時間:{_local(a.get('startsAt'))}(台北)\n"
                f"• {ann.get('summary')}\n狀態:監控系統已自動偵測,值班工程師已同步收到通知並開始確認。")
    return (f"【監控通知|已恢復】{labels.get('project')}\n• {ann.get('summary')}\n"
            f"中斷區間:{_local(a.get('startsAt'))} – {_local(a.get('endsAt'))}\n狀態:服務已恢復正常。")


# --------------------------------------------------------------------------- 維護窗口
class MaintenanceBody(BaseModel):
    client: str
    duration_minutes: int = 120
    comment: str = "環境更新"
    created_by: str = "ops"
    starts_at: Optional[datetime] = None


@app.post("/maintenance", dependencies=[Depends(auth)])
def create_maintenance(body: MaintenanceBody) -> dict:
    if not registry.client(body.client):
        raise HTTPException(404, f"未知客戶 {body.client}")
    starts = body.starts_at or _now()
    ends = starts + timedelta(minutes=body.duration_minutes)
    try:
        sid = prom.create_silence(body.client, starts, ends, body.comment, body.created_by)
    except Exception as e:
        raise HTTPException(502, f"Alertmanager silence 建立失敗:{e}")
    with db.tx() as con:
        cur = con.execute(
            "INSERT INTO maintenance_windows(client, starts_at, ends_at, comment, created_by, silence_id) VALUES (?,?,?,?,?,?)",
            (body.client, _iso(starts), _iso(ends), body.comment, body.created_by, sid))
        mid = cur.lastrowid
    return {"id": mid, "silence_id": sid, "starts_at": _iso(starts), "ends_at": _iso(ends)}


@app.get("/maintenance", dependencies=[Depends(auth)])
def list_maintenance(client: Optional[str] = None, active: bool = True) -> dict:
    now = db.now_iso()
    sql, params = "SELECT * FROM maintenance_windows", []
    conds = []
    if client:
        conds.append("client=?"); params.append(client)
    if active:
        conds.append("ends_at>? AND ended_early_at IS NULL"); params.append(now)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    with db.connect() as con:
        rows = [dict(r) for r in con.execute(sql + " ORDER BY starts_at DESC LIMIT 100", params)]
    return {"items": rows}


@app.delete("/maintenance/{mid}", dependencies=[Depends(auth)])
def end_maintenance(mid: int) -> dict:
    with db.tx() as con:
        row = con.execute("SELECT * FROM maintenance_windows WHERE id=?", (mid,)).fetchone()
        if not row:
            raise HTTPException(404, "not found")
        if row["silence_id"]:
            try:
                prom.expire_silence(row["silence_id"])
            except Exception as e:
                raise HTTPException(502, f"Alertmanager silence 結束失敗:{e}")
        con.execute("UPDATE maintenance_windows SET ended_early_at=? WHERE id=?", (db.now_iso(), mid))
    return {"ok": True, "id": mid}


@app.get("/silences/active", dependencies=[Depends(auth)])
def silences(client: Optional[str] = None) -> dict:
    try:
        return {"items": prom.active_silences(client)}
    except Exception as e:
        raise HTTPException(502, f"Alertmanager 查詢失敗:{e}")


@app.get("/alerts/active", dependencies=[Depends(auth)])
def alerts(client: Optional[str] = None) -> dict:
    try:
        return {"items": prom.active_alerts(client)}
    except Exception as e:
        raise HTTPException(502, f"Alertmanager 查詢失敗:{e}")


# --------------------------------------------------------------------------- 月報
@app.get("/report/monthly", dependencies=[Depends(auth)])
def monthly_report(client: str, month: Optional[str] = None, format: str = "json"):
    month = month or report.previous_month()
    try:
        data = report.build(client, month)
    except KeyError as e:
        raise HTTPException(404, str(e))
    if format == "json":
        return _jsonable(data)
    if format in ("md", "html"):
        return Response(report.render(data, format), media_type="text/markdown" if format == "md" else "text/html")
    raise HTTPException(400, "format 需為 json / md / html")


class DispatchBody(BaseModel):
    month: Optional[str] = None
    clients: Optional[list[str]] = None   # None = 全部
    channels: list[str] = ["telegram", "email"]


@app.post("/report/monthly/dispatch", dependencies=[Depends(auth)])
def dispatch_reports(body: DispatchBody) -> dict:
    month = body.month or report.previous_month()
    slugs = body.clients or [c["slug"] for c in registry.clients()]
    results = {}
    for slug in slugs:
        c = registry.client(slug)
        if not c:
            results[slug] = {"error": "unknown client"}
            continue
        data = report.build(slug, month)
        md = report.render(data, "md")
        html_doc = report.render(data, "html")
        r = {}
        if "telegram" in body.channels and c.get("telegram_chat_id"):
            summary = (f"<b>【維運月報】{html.escape(c['name'])} {month}</b>\n"
                       f"整體可用率:{report._pct(data['availability'])}\n"
                       f"事件:{data['incident_count']} 件(非計畫 {data['unplanned_count']} 件)\n"
                       f"非計畫中斷:{report._fmt_dur(data['downtime_seconds'])}\n"
                       f"完整報表已寄至 Email。")
            try:
                notify.telegram_send(c["telegram_chat_id"], summary)
                r["telegram"] = "sent"
            except Exception as e:  # noqa: BLE001
                r["telegram"] = f"failed: {e}"
        if "email" in body.channels and c.get("emails"):
            try:
                notify.email_send(c["emails"], f"【維運月報】{c['name']} {month}", html_doc, md)
                r["email"] = "sent"
            except Exception as e:  # noqa: BLE001
                r["email"] = f"failed: {e}"
        results[slug] = r
    return {"month": month, "results": results}


def _jsonable(obj):
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, float) and obj != obj:
        return None
    return obj
