"""網頁儀表板：度數趨勢、每日用量、所有讀數紀錄。

只在家裡的網路開放（預設 http://<這台 Mac 的 IP>:8788），不經過 Cloudflare 通道。
"""

import csv
import io
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_file

from . import BUILD_TIME, __version__
from .config import Config, load_section, update_config
from . import check
from .billing import billing_payload, load_billing
from .decimals import decimal_templates
from .learn import forget
from .reading import take_reading
from .storage import (Record, active_chat_kinds, all_htgas_bills, all_records, htgas_sync_status,
                      known_chats, get_record, last_report,
                      latest_with_cells, set_decimals, set_status)

log = logging.getLogger("gas_bot")
HTML = Path(__file__).with_name("dashboard.html")
LOGS_HTML = Path(__file__).with_name("logs.html")
NOON = 12 * 60


@dataclass
class DailyPoint:
    day: date
    reading: float  # 含小數
    time: str
    source: str
    display: str = ""


def _minutes(iso: str) -> int:
    t = datetime.fromisoformat(iso)
    return t.hour * 60 + t.minute


def daily_points(records: list[Record]) -> list[DailyPoint]:
    """每天取一筆代表讀數：優先用排程那筆，沒有的話取最接近中午的成功讀數。"""
    by_day: dict[date, list[Record]] = defaultdict(list)
    for r in records:
        if r.status == "ok" and r.number is not None:
            by_day[datetime.fromisoformat(r.time).date()].append(r)
    points = []
    for day in sorted(by_day):
        rs = by_day[day]
        scheduled = [r for r in rs if r.source == "schedule"]
        pick = scheduled[0] if scheduled else min(rs, key=lambda r: abs(_minutes(r.time) - NOON))
        points.append(DailyPoint(day, pick.number, pick.time, pick.source, pick.display))  # type: ignore[arg-type]
    return points


def usage_series(points: list[DailyPoint]) -> list[dict]:
    """相鄰兩天的差值。中間有缺的天數時，用量平均分攤（per_day），並註明跨了幾天。"""
    out = []
    for prev, cur in zip(points, points[1:]):
        gap = (cur.day - prev.day).days
        total = round(cur.reading - prev.reading, 2)
        out.append({"day": cur.day.isoformat(), "total": total, "gap_days": gap,
                    "per_day": round(total / gap, 2), "from": prev.day.isoformat()})
    return out


def _value_on_or_before(points: list[DailyPoint], day: date) -> DailyPoint | None:
    cands = [p for p in points if p.day <= day]
    return cands[-1] if cands else None


MAX_BASE_GAP_DAYS = 3  # 近 7 天 / 本月的起點讀數最多可以早幾天


def summary(records: list[Record], points: list[DailyPoint], price: float | None = None) -> dict:
    ok = [r for r in records if r.status == "ok"]
    latest_ok = ok[-1] if ok else None
    last_any = records[-1] if records else None
    today = date.today()

    def used_since(start: date) -> dict | None:
        base = _value_on_or_before(points, start)
        if base is None or (start - base.day).days > MAX_BASE_GAP_DAYS:
            # 起點前沒有讀數，或最近一筆離起點太遠（例如手動補的帳單度數）：改從期間內第一筆讀數起算
            base = next((p for p in points if p.day > start), None)
        if not (latest_ok and base):
            return None
        value = round(latest_ok.number - base.reading, 2)  # type: ignore[operator]
        return {"value": value, "since": base.day.isoformat(),
                "cost": None if price is None else round(value * price)}

    month_start = today.replace(day=1) - timedelta(days=1)  # 上個月最後一天的讀數當起點
    return {
        "latest": None if not latest_ok else {"reading": latest_ok.number, "display": latest_ok.display,
                                              "time": latest_ok.time},
        "pending": sum(1 for r in records if r.status == "pending"),
        "last_attempt": None if not last_any else {"status": last_any.status, "time": last_any.time,
                                                   "source": last_any.source, "note": last_any.note},
        "week": used_since(today - timedelta(days=7)),
        "month": used_since(month_start),
        "days_recorded": len(points),
    }


def decimal_payload(cfg: Config) -> dict:
    """小數辨識的狀態：哪些數字有樣本、最近一次的小數格圖（教數字用）。"""
    if cfg.decimal is None:
        return {"enabled": False}
    t = decimal_templates(cfg.templates_dir)
    recent = latest_with_cells(cfg.data_dir, 1)
    latest = None
    if recent:
        r = recent[0]
        latest = {"id": r.id, "time": r.time, "cells": r.cells, "decimals": r.decimals, "status": r.status,
                  "display": r.display, "reading": r.reading}
    return {"enabled": True, "read_digits": cfg.decimal.read_digits, "counts": t.count(),
            "missing": [d for d in range(10) if d not in t.samples], "latest": latest}


def htgas_payload(cfg: Config) -> dict:
    """欣泰石油氣帳單歷史 + 同步狀態。"""
    from . import htgas as htgas_mod
    s = htgas_mod.load_settings()
    status = htgas_sync_status(cfg.data_dir)
    return {
        "enabled": s.enabled,
        "configured": s.configured,
        "user_no_masked": s.user_no_masked if s.configured else "",
        "user_name_masked": s.user_name_masked if s.configured else "",
        "bills": all_htgas_bills(cfg.data_dir),  # 最新的在前
        "last_try_at": status["last_try_at"],
        "last_ok_at": status["last_ok_at"],
        "last_error": status["last_error"],
        "captcha_tries": status["captcha_tries"],
        "query_url": htgas_mod.PAGE_URL,
    }


def build_payload(cfg: Config) -> dict:
    records = all_records(cfg.data_dir)
    points = daily_points(records)
    caps = check.caps_from(records, cfg.check)
    bill = load_billing()
    price = bill.price if bill else None
    usage = usage_series(points)
    if price is not None:
        for u in usage:
            u["cost"] = round(u["total"] * price)
    latest_ok = next((r for r in reversed(records) if r.status == "ok" and r.number is not None), None)
    return {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "version": __version__,
        "build_time": BUILD_TIME,
        "summary": summary(records, points, price),
        "daily": [{"day": p.day.isoformat(), "reading": p.reading, "display": p.display, "time": p.time,
                   "source": p.source} for p in points],
        "decimal": decimal_payload(cfg),
        "check": caps.describe(),
        "usage": usage,
        "billing": billing_payload(points, latest_ok.number if latest_ok else None,
                                   latest_ok.time if latest_ok else None, date.today()),
        "htgas": htgas_payload(cfg),
        "records": [{"id": r.id, "time": r.time, "reading": r.reading, "display": r.display, "status": r.status,
                     "source": r.source, "cells": r.cells,
                     "note": r.note, "image": Path(r.image).name if r.image else ""}
                    for r in reversed(records[-200:])],
    }


@dataclass
class Services:
    """儀表板要用到的背景服務。沒開 LINE Bot（--no-line）時 bot / reporter 是 None。"""
    cfg: Config
    scheduler: object | None = None
    bot: object | None = None
    reporter: object | None = None
    weekly: object | None = None  # Discord 週報（WeeklyReporter）


def _iso(t: datetime | None) -> str | None:
    return t.isoformat(timespec="minutes") if t else None


def settings_payload(sv: Services) -> dict:
    from .report import load_report_settings, next_report

    sched = load_section("schedule")
    rs = load_report_settings()
    times = sched.get("daily_times", ["12:00"])
    h, m = (int(x) for x in times[0].split(":")) if times else (12, 0)
    now = datetime.now()
    next_record = sv.scheduler.next_run(now) if sv.scheduler and getattr(sv.scheduler, "enabled", True) else None
    if sv.bot:
        sv.bot.fill_chat_names()
    chats = known_chats(sv.cfg.data_dir)
    by_id = {c["chat_id"]: c for c in chats}
    users = [c for c in chats if c["kind"] == "user"]
    return {
        "daily_time": f"{h:02d}:{m:02d}",
        "daily_times": times,
        "schedule_enabled": bool(sched.get("enabled", True)),
        "report_enabled": rs.enabled,
        "months": rs.months,
        "day": rs.day,
        "message": str(load_section("report").get("message", "")).strip(),
        "next_record": _iso(next_record),
        "next_report": _iso(next_report(now, rs, h, m)) if sched.get("enabled", True) else None,
        "line_running": sv.bot is not None,
        "chats": chats,  # Bot 目前所在的聊天（含名稱），給「修改設定」選定期回報的群組
        # 定期回報的對象；Bot 已經不在裡面的也列出來（present = False），提醒要重新選
        "report_to": [{**by_id.get(c, {"chat_id": c, "kind": "", "name": ""}), "present": c in by_id} for c in rs.to],
        "user_count": len(users),  # 儀表板按鈕只發給一對一的好友
        "last_report": last_report(sv.cfg.data_dir),
        "discord_ready": bool(sv.weekly and sv.weekly.ready),
        "weekly_enabled": bool(sv.weekly and sv.weekly.ws.enabled),
        "weekly_weekday": sv.weekly.ws.weekday_name if sv.weekly else "",
        "next_weekly": _iso(sv.weekly.next_run(now, h, m)) if sv.weekly and sched.get("enabled", True) else None,
        "price_per_m3": (b := load_billing()) and b.price,
        "basic_fee_per_month": b and b.basic_fee_per_month,
    }


def validate_settings(body: dict) -> tuple[dict, str | None]:
    try:
        t = str(body["daily_time"]).strip()
        h, m = (int(x) for x in t.split(":"))
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError
    except (KeyError, ValueError):
        return {}, "每日時間格式要是 HH:MM，例如 12:00"
    try:
        months = sorted({int(x) for x in body.get("months", [])})
    except (TypeError, ValueError):
        return {}, "月份格式不對"
    if not months or any(not 1 <= x <= 12 for x in months):
        return {}, "至少要選一個月份"
    try:
        day = int(body.get("day"))
    except (TypeError, ValueError):
        return {}, "日期要是 1～31 的數字"
    if not 1 <= day <= 31:
        return {}, "日期要是 1～31 的數字"
    message = str(body.get("message", "")).replace("\r\n", "\n").strip()
    if "{reading}" not in message:
        return {}, "回報文字裡要有 {reading}（會換成度數）"
    if len(message) > 1000:
        return {}, "回報文字太長（最多 1000 字）"
    try:
        message.format(reading="1533.46", time="12/24 12:00")
    except (KeyError, IndexError, ValueError):
        return {}, "回報文字的大括號只能用 {reading} 和 {time}"
    billing: dict = {}
    if body.get("price_per_m3") not in (None, ""):
        try:
            price = round(float(body["price_per_m3"]), 2)
            fee = round(float(body.get("basic_fee_per_month", 0)), 0)
        except (TypeError, ValueError):
            return {}, "單價和基本費要是數字"
        if not 1 <= price <= 100:
            return {}, "每度單價要在 1～100 元之間"
        if not 0 <= fee <= 5000:
            return {}, "基本費要在 0～5000 元之間"
        current = load_billing()
        billing = {"price_per_m3": price, "basic_fee_per_month": int(fee)}
        if current is None or abs(current.price - price) > 1e-9:
            billing["price_since"] = date.today().isoformat()  # 改了單價：從今天起算
    report = {"enabled": bool(body.get("report_enabled", True)), "months": months, "day": day, "message": message}
    if "report_to" in body:  # 定期回報發到哪個聊天（抄表員的群組）；"" = 不發 LINE
        to = str(body.get("report_to") or "").strip()
        if to and not re.fullmatch(r"[CRU][0-9a-f]{32}", to):
            return {}, "聊天 ID 格式不對"
        report["to"] = [to] if to else []
    changes = {
        "schedule": {"daily_times": [f"{h:02d}:{m:02d}"]},
        "report": report,
    }
    if billing:
        changes["billing"] = billing
    return changes, None


def create_dashboard(cfg: Config, services: Services | None = None) -> Flask:
    app = Flask(__name__)
    sv = services or Services(cfg=cfg)
    image_dirs = [cfg.data_dir / d for d in ("unknown", "rejected", "pending", "learned")]
    cells_dir = cfg.data_dir / "decimal_cells"

    @app.get("/")
    def index():
        return Response(HTML.read_text(encoding="utf-8"), mimetype="text/html")

    @app.get("/api/data")
    def data():
        return jsonify(build_payload(cfg))

    @app.post("/api/read-now")
    def read_now():
        out = take_reading(cfg, source="dashboard")
        return jsonify({"status": out.status, "value": out.display, "text": out.text, "problem": out.problem})

    @app.post("/api/records/<int:rec_id>/status")
    def change_status(rec_id: int):
        """手動確認：待確認 → 正確（ok）或誤讀（rejected）；確認過的也可以改成誤讀。"""
        body = request.get_json(silent=True) or {}
        status = body.get("status")
        rec = get_record(cfg.data_dir, rec_id)
        if rec is None or rec.reading is None:
            return jsonify({"error": "找不到這筆讀數"}), 404
        if status not in ("ok", "rejected"):
            return jsonify({"error": "狀態只能是 ok 或 rejected"}), 400
        set_status(cfg.data_dir, rec_id, status, "儀表板手動確認正確" if status == "ok" else "儀表板手動標記誤讀")
        log.info("儀表板把讀數 %s（%s）改成 %s", rec.display, rec.time, status)
        if status == "rejected":  # 那次自動學的整數樣本也一起刪掉
            stamp = datetime.fromisoformat(rec.time).strftime("%Y%m%d_%H%M%S")
            for f in forget(cfg.templates_dir, stamp):
                log.info("刪掉自動學的樣本 %s", f.relative_to(cfg.templates_dir.parent))
        return jsonify({"ok": True})

    @app.get("/cells/<name>")
    def cells(name: str):
        """小數格的放大增強圖。"""
        if "/" in name or "\\" in name or not name.endswith(".png") or not (cells_dir / name).is_file():
            abort(404)
        return send_file(cells_dir / name, mimetype="image/png", max_age=0)

    @app.post("/api/decimal/teach")
    def teach_decimal():
        """把某次讀數的小數格存成樣本（人工告訴它是哪個數字），並更新那筆紀錄的小數。"""
        if cfg.decimal is None:
            return jsonify({"error": "config.toml 沒有開啟小數辨識"}), 400
        body = request.get_json(silent=True) or {}
        digits = str(body.get("digits", "")).strip()
        rec = get_record(cfg.data_dir, int(body.get("id", 0) or 0))
        if rec is None or not rec.cells:
            return jsonify({"error": "找不到這次的小數格圖"}), 404
        if not digits.isdigit() or not 1 <= len(digits) <= cfg.decimal.read_digits:
            return jsonify({"error": f"請輸入 1～{cfg.decimal.read_digits} 位數字（例如 46）"}), 400
        import cv2
        t = decimal_templates(cfg.templates_dir)
        added = []
        for i, ch in enumerate(digits):
            cell = cv2.imread(str(cells_dir / f"{rec.cells}_d{i + 1}.png"), cv2.IMREAD_GRAYSCALE)
            if cell is None:
                return jsonify({"error": f"第 {i + 1} 位的格子圖不見了"}), 404
            t.add(int(ch), cell, f"{rec.cells}_d{i + 1}")
            added.append(ch)
        if rec.reading is not None and rec.status in ("ok", "pending"):
            set_decimals(cfg.data_dir, rec.id, digits)  # type: ignore[arg-type]
        log.info("儀表板教了小數 %s（%s），目前樣本：%s", digits, rec.time, t.count())
        return jsonify({"ok": True, "counts": t.count()})

    @app.get("/logs")
    def logs_page():
        return Response(LOGS_HTML.read_text(encoding="utf-8"), mimetype="text/html")

    @app.get("/api/logs")
    def logs():
        """data/gas.log 最後幾行（最多 2000 行）。"""
        n = max(1, min(2000, request.args.get("lines", 400, type=int)))
        path = cfg.data_dir / "gas.log"
        if not path.exists():
            return jsonify({"lines": [], "note": "還沒有執行紀錄（用 bot 指令啟動後才會有）"})
        from collections import deque
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [line.rstrip("\n") for line in deque(f, maxlen=n)]
        return jsonify({"lines": lines})

    @app.get("/api/settings")
    def get_settings():
        return jsonify(settings_payload(sv))

    @app.post("/api/settings")
    def save_settings():
        changes, err = validate_settings(request.get_json(silent=True) or {})
        if err:
            return jsonify({"error": err}), 400
        try:
            update_config(changes)
        except (ValueError, OSError) as e:
            return jsonify({"error": f"存檔失敗：{e}"}), 500
        if sv.scheduler:
            sv.scheduler.reload()
        if sv.reporter:
            sv.reporter.reload()
        log.info("儀表板修改了設定：%s", changes)
        return jsonify(settings_payload(sv))

    @app.post("/api/report-now")
    def report_now():
        """立即截圖，讀到後發到 LINE（所有聊天）和 Discord。只有這個會真的截圖。"""
        line_ok = bool(sv.reporter and sv.reporter.button_targets())  # 只發一對一的好友，不發群組
        discord_ok = bool(sv.weekly and sv.weekly.ready)
        if not line_ok and not discord_ok:
            return jsonify({"error": "LINE Bot 沒有在執行或沒有聊天，Discord 也沒有設定"}), 400
        out = take_reading(cfg, source="dashboard")
        if not out.ok:
            label = {"pending": "讀數待確認", "rejected": "判定誤讀", "unknown_digit": "有數字認不出來",
                     "capture_failed": "截圖失敗"}.get(out.status, out.status)
            return jsonify({"error": f"{label}，沒有發出去：{out.display} {out.problem or out.text}".strip()}), 200
        result: dict = {"value": out.display, "sent": 0, "errors": [], "discord": None}
        if line_ok:
            result["sent"], result["errors"] = sv.reporter.report_now(out)
        if discord_ok:
            err = sv.weekly.send_reading(out)
            result["discord"] = "sent" if err is None else err
        return jsonify(result)

    @app.post("/api/htgas/sync")
    def htgas_sync():
        """手動觸發欣泰帳單查詢（儀表板的「立即更新」按鈕）。
        htgas.run_sync 自己會做節流（MIN_INTERVAL 秒）和驗證碼重試。"""
        from . import htgas as htgas_mod
        result = htgas_mod.run_sync(cfg)
        friendly = {
            "not_configured": "還沒設定欣泰帳號（.env 的 HTGAS_USER_NO / HTGAS_USER_NAME）",
            "disabled": "欣泰查詢已關閉（config.toml [htgas] enabled=false）",
            "rate_limited": f"剛剛才查過，請等一下再試（兩次查詢至少間隔 {htgas_mod.MIN_INTERVAL} 秒）",
        }
        if result.ok:
            return jsonify({
                "ok": True,
                "bills_count": len(result.bills),
                "captcha_tries": result.captcha_tries,
                "message": f"抓到 {len(result.bills)} 期帳單（驗證碼第 {result.captcha_tries} 次過關）",
            })
        return jsonify({
            "ok": False,
            "error": result.error,
            "message": friendly.get(result.error, result.error),
            "captcha_tries": result.captcha_tries,
        }), (429 if result.error == "rate_limited" else 200)

    @app.post("/api/discord-report")
    def discord_report():
        """在 Discord 發週報 / 月報：只用資料庫整理，不截圖。body: {"kind": "weekly" | "monthly"}"""
        kind = (request.get_json(silent=True) or {}).get("kind")
        if kind not in ("weekly", "monthly"):
            return jsonify({"error": "kind 要是 weekly 或 monthly"}), 400
        if not (sv.weekly and sv.weekly.ready):
            return jsonify({"error": "Discord 沒有設定（.env 的 DISCORD_WEBHOOK_URL）"}), 400
        err = sv.weekly.send_db_report(kind)
        return jsonify({"error": err} if err else {"ok": True})

    @app.get("/latest.jpg")
    def latest():
        path = cfg.data_dir / "latest.jpg"
        if not path.exists():
            abort(404)
        return send_file(path, mimetype="image/jpeg", max_age=0)

    @app.get("/shot/<name>")
    def shot(name: str):
        """無法辨識或判定誤讀時保留的截圖。"""
        if "/" in name or "\\" in name or not name.endswith(".jpg"):
            abort(404)
        for d in image_dirs:
            if (d / name).is_file():
                return send_file(d / name, mimetype="image/jpeg")
        abort(404)

    @app.get("/export.csv")
    def export():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["time", "reading", "value", "status", "source", "note", "image"])
        for r in all_records(cfg.data_dir):
            w.writerow([r.time, "" if r.reading is None else r.reading, r.display, r.status, r.source, r.note, r.image])
        name = f"gas_readings_{date.today():%Y%m%d}.csv"
        return Response("﻿" + buf.getvalue(), mimetype="text/csv",  # BOM 讓 Excel 正確顯示中文
                        headers={"Content-Disposition": f"attachment; filename={name}"})

    return app
