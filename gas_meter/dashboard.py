"""網頁儀表板：度數趨勢、每日用量、所有讀數紀錄。

只在家裡的網路開放（預設 http://<這台 Mac 的 IP>:8788），不經過 Cloudflare 通道。
"""

import csv
import io
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_file

from . import BUILD_TIME, __version__
from .config import Config, load_section, update_config
from . import check
from .billing import billing_payload, load_billing
from .gasprice import auto_price_enabled
from .boost import MAX_SHOTS, Booster, boost_payload
from .decimals import decimal_templates
from .learn import forget
from .reading import take_reading
from .storage import (Record, all_htgas_bills, all_records, htgas_sync_status, get_record,
                      last_shot_time, latest_with_cells,
                      set_decimals, set_status)

log = logging.getLogger("gas_bot")
HTML = Path(__file__).with_name("dashboard.html")
LOGS_HTML = Path(__file__).with_name("logs.html")
PORTAL_HTML = Path(__file__).with_name("portal.html")


@dataclass
class DailyPoint:
    day: date
    reading: float  # 含小數
    time: str
    source: str
    display: str = ""


def daily_points(records: list[Record]) -> list[DailyPoint]:
    """每天取最後一筆完整成功讀數。每日用量 = 當天最後一筆 − 前一天最後一筆。

    一天只有一筆（舊的中午讀數）時，結果和以前一樣。小數沒讀全（1536.?0）不算：
    拿 1536.0 比 1536.46 會變倒退；新版讀數管線已經不會存成 ok，這裡再過濾一次擋舊資料。
    """
    by_day: dict[date, Record] = {}
    for r in records:
        if r.status != "ok" or r.number is None or r.decimals_unknown():
            continue
        day = datetime.fromisoformat(r.time).date()
        cur = by_day.get(day)
        if cur is None or (r.time, r.id or 0) > (cur.time, cur.id or 0):
            by_day[day] = r
    return [DailyPoint(day, rec.number, rec.time, rec.source, rec.display)  # type: ignore[arg-type]
            for day, rec in sorted(by_day.items())]


def usage_series(points: list[DailyPoint]) -> list[dict]:
    """相鄰兩天的差值。中間有缺的天數時，用量平均分攤（per_day），並註明跨了幾天。"""
    out = []
    for prev, cur in zip(points, points[1:]):
        gap = (cur.day - prev.day).days
        total = round(cur.reading - prev.reading, 2)
        out.append({"day": cur.day.isoformat(), "total": total, "gap_days": gap,
                    "per_day": round(total / gap, 2), "from": prev.day.isoformat()})
    return out


RECORD_LIMIT = 400  # 每小時一筆時，大約兩週又多一點

# 走勢圖範圍：天數含今天，None 是全部。一個月讀數超過這個數就改成每 3 小時一點。
TREND_RANGES = {"14d": 14, "30d": 30, "182d": 182, "365d": 365, "730d": 730, "all": None}
TREND_HOURLY_CAP = 800


def _trend_point(r: Record) -> dict:
    t = datetime.fromisoformat(r.time)
    return {"day": t.date().isoformat(), "time": r.time, "reading": r.number, "display": r.display,
            "source": r.source}


def trend_for_range(records: list[Record], range_key: str = "14d", today: date | None = None) -> tuple[list[dict], str]:
    """走勢圖的點和說明。只含成功讀數；value 空白時用整數。

    兩週：每一筆。一個月：每一筆，超過約 800 筆就每 3 小時留最後一筆。
    半年以上（含全部）：每天最後一筆。
    """
    days = TREND_RANGES.get(range_key, 14)
    today = today or date.today()
    start, _ = range_bounds(range_key, today)
    ok = []
    for r in records:
        if r.status != "ok" or r.number is None or r.source == "manual" or r.decimals_unknown():
            continue
        t = datetime.fromisoformat(r.time)
        if start <= t.date() <= today:
            ok.append(r)
    ok.sort(key=lambda r: (r.time, r.id or 0))
    if days is None or days >= 182:
        mode = "daily"
    elif days > 14 and len(ok) > TREND_HOURLY_CAP:
        mode = "3h"
    else:
        mode = "all"
    if mode == "daily":
        by_day: dict[date, Record] = {}
        for r in ok:
            by_day[datetime.fromisoformat(r.time).date()] = r
        chosen = [by_day[d] for d in sorted(by_day)]
    elif mode == "3h":
        buckets: dict[tuple, Record] = {}
        for r in ok:
            t = datetime.fromisoformat(r.time)
            buckets[(t.date(), t.hour // 3)] = r
        chosen = [buckets[k] for k in sorted(buckets)]
    else:
        chosen = ok
    captions = {
        ("14d", "all"): "最近兩週的每一次成功讀數（約每小時一點）。",
        ("30d", "all"): "最近一個月的每一次成功讀數。",
        ("30d", "3h"): "最近一個月。讀數較多，每 3 小時留最後一筆。",
        ("182d", "daily"): "最近半年，每天一點（當天最後一筆成功讀數）。",
        ("365d", "daily"): "最近一年，每天一點（當天最後一筆成功讀數）。",
        ("730d", "daily"): "最近兩年，每天一點（當天最後一筆成功讀數）。",
        ("all", "daily"): "全部紀錄，每天一點（當天最後一筆成功讀數）。",
    }
    return [_trend_point(r) for r in chosen], captions.get((range_key, mode), "成功讀數的走勢。")


def range_bounds(range_key: str, today: date) -> tuple[date, date]:
    days = TREND_RANGES.get(range_key, 14)
    if days is None:
        return date.min, today
    return today - timedelta(days=days - 1), today


def bill_read_date(ym: str, read_day: int = 20, read_months: tuple[int, ...] = (2, 4, 6, 8, 10, 12)) -> date:
    """欣泰帳單沒有實際抄表日，只有收據年月（例如 202611）。

    指針度數是抄表當下的度數，帳單稍後才開。點放在收據月份 1 日之前、
    最近的一個抄表日（[htgas.read_day]，預設雙月 20 日）。202611 → 2026-10-20。
    """
    import calendar
    year, month = int(ym[:4]), int(ym[4:6])
    first = date(year, month, 1)
    months = set(read_months)
    for i in range(1, 80):
        d = first - timedelta(days=i)
        last = calendar.monthrange(d.year, d.month)[1]
        if d.month in months and d.day == min(int(read_day), last):
            return d
    return first


def _bill_point(day: date, reading: float, *, ym: str, usage, amount, status: str, source: str) -> dict:
    shown = str(int(reading)) if reading == int(reading) else f"{reading:g}"
    return {
        "day": day.isoformat(),
        "time": datetime(day.year, day.month, day.day, 12, 0).isoformat(timespec="seconds"),
        "reading": float(reading), "display": shown, "ym": ym,
        "usage": usage, "amount": amount, "status": status, "source": source,
    }


def bill_series(bills: list, manuals: list[Record], range_key: str = "14d", today: date | None = None,
                read_day: int = 20, read_months: tuple[int, ...] = (2, 4, 6, 8, 10, 12)) -> list[dict]:
    """選定範圍內的帳單指針，加上沒有對上帳單的手動補讀。同一抄表不要畫兩次。"""
    today = today or date.today()
    start, end = range_bounds(range_key, today)
    points = []
    for b in bills:
        ym = str(b["ym"] if isinstance(b, dict) else b.ym)
        if len(ym) != 6 or not ym.isdigit():
            continue
        pointer = float(b["pointer"] if isinstance(b, dict) else b.pointer)
        usage = float(b["usage"] if isinstance(b, dict) else b.usage)
        amount = float(b["amount"] if isinstance(b, dict) else b.amount)
        status = str(b["status"] if isinstance(b, dict) else b.status)
        day = bill_read_date(ym, read_day, read_months)
        if start <= day <= end:
            points.append(_bill_point(day, pointer, ym=ym, usage=usage, amount=amount, status=status, source="bill"))
    for r in manuals:
        if r.status != "ok" or r.source != "manual" or r.number is None:
            continue
        day = datetime.fromisoformat(r.time).date()
        if not (start <= day <= end):
            continue
        same = any(abs((day - date.fromisoformat(p["day"])).days) <= 10 and int(r.number) == int(p["reading"])
                   for p in points)
        if same:
            continue
        points.append(_bill_point(day, r.number, ym="", usage=None, amount=None, status="", source="manual"))
    points.sort(key=lambda p: (p["time"], p["source"]))
    return points


def trend_caption(base: str, bills: list[dict], read_day: str = "雙月 20 日") -> str:
    if not bills:
        return base
    return base + (f"橘色虛線方點是帳單抄表：抄表日暫定{read_day}，"
                   "欣泰帳單只寫收據月份，沒有寫哪一天抄的，所以日期可能有落差。")


def trend_series(records: list[Record], points: list[DailyPoint], today: date | None = None) -> list[dict]:
    """走勢圖預設範圍（兩週、每一筆成功讀數）。points 保留給舊呼叫，範圍改由 trend_for_range 決定。"""
    del points
    series, _caption = trend_for_range(records, "14d", today)
    return series


# 首頁用量卡：往回推固定長度，不用日曆的「月」，每個月 1 日才不會沒資料可看。
# 值是（時間長度, 起點讀數最多可以比起點早多久）。
USAGE_WINDOWS = {
    "h24": (timedelta(hours=24), timedelta(hours=3)),
    "d7": (timedelta(days=7), timedelta(days=1)),
    "d30": (timedelta(days=30), timedelta(days=3)),
}


def rolling_usage(ok: list[Record], window: timedelta, max_early: timedelta, price: float | None,
                  now: datetime) -> dict | None:
    """最新讀數往回推 window 的用量。ok 要是依時間排好的完整成功讀數。

    起點取離「最新讀數 − window」最近的一筆。每小時讀一次，前後會差幾秒，只取「之前」會多算一小時。
    起點前那筆太早（例如手動補的帳單度數）就改用期間內第一筆，partial=True 表示紀錄不滿這段時間。
    最新讀數本身已經比 window 還舊時回 None，不拿舊資料冒充「過去 24 小時」。
    """
    if not ok:
        return None
    latest = ok[-1]
    end = datetime.fromisoformat(latest.time)
    if now - end > window:
        return None
    start = end - window
    timed = [(datetime.fromisoformat(r.time), r) for r in ok[:-1]]
    before = next(((t, r) for t, r in reversed(timed) if t <= start), None)
    after = next(((t, r) for t, r in timed if t > start), None)
    if before and start - before[0] > max_early:
        before = None
    cands = [c for c in (before, after) if c]
    if not cands:
        return None
    t, base = min(cands, key=lambda c: abs(c[0] - start))
    value = round(latest.number - base.number, 2)  # type: ignore[operator]
    return {"value": value, "since": base.time, "partial": t - start > max_early,
            "cost": None if price is None else round(value * price)}


def summary(records: list[Record], points: list[DailyPoint], price: float | None = None,
            now: datetime | None = None) -> dict:
    # 小數沒讀全（1536.?0）不算完整成功：hero 沿用上次正確讀數、不出現「?」。舊版 reading.py
    # 存成 ok 的 partial 讀數也要在這擋掉。
    ok = [r for r in records if r.status == "ok" and r.number is not None and not r.decimals_unknown()]
    latest_ok = ok[-1] if ok else None
    last_any = records[-1] if records else None
    now = now or datetime.now()
    return {
        "latest": None if not latest_ok else {"reading": latest_ok.number, "display": latest_ok.display,
                                              "time": latest_ok.time},
        "pending": sum(1 for r in records if r.status == "pending"),
        "suspect": sum(1 for r in records if r.status == "suspect"),
        "last_attempt": None if not last_any else {"status": last_any.status, "time": last_any.time,
                                                   "source": last_any.source, "note": last_any.note},
        "usage": {k: rolling_usage(ok, w, early, price, now) for k, (w, early) in USAGE_WINDOWS.items()},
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
                  "display": r.display, "reading": r.reading, "note": r.note}
    return {"enabled": True, "shot_time": last_shot_time(cfg.data_dir), "read_digits": cfg.decimal.read_digits, "counts": t.count(),
            "missing": [d for d in range(10) if d not in t.samples], "latest": latest}


def gasline_payload(cfg: Config) -> dict:
    """抄表網頁自動回報的狀態。不含帳密。"""
    from . import gasline as gasline_mod
    from .storage import last_gasline_report
    s = gasline_mod.load_settings()
    last = last_gasline_report(cfg.data_dir) or {}
    idle = ""
    if not s.enabled:
        idle = "自動回報已關閉"
    elif not s.url:
        idle = "還沒設定回報網址（config.toml [gasline] url）"
    elif not s.email or not s.password:
        idle = "還沒設定 LINE 帳密（.env 的 GASLINE_LINE_EMAIL / GASLINE_LINE_PASSWORD）"
    return {
        "enabled": s.enabled,
        "configured": s.configured,
        "idle_reason": idle,
        "describe": gasline_mod.report_day_text(s),
        "url_set": bool(s.url),
        "email_masked": s.email_masked if s.email else "",
        "running": gasline_mod.is_running(),
        "last": last,
        "next": (n.isoformat(timespec="minutes") if (n := gasline_mod.next_report_at(datetime.now(), s)) else None),
        "latest_reading": gasline_mod.latest_confirmed_int(cfg.data_dir),
    }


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


def _billing_with_price_check(points, latest_ok, cfg: Config) -> dict:
    payload = billing_payload(points, latest_ok.number if latest_ok else None,
                              latest_ok.time if latest_ok else None, date.today())
    if payload.get("enabled"):
        from .gasprice import dashboard_fields
        payload.update(dashboard_fields(cfg.data_dir))
    return payload


def _health_payload(cfg: Config, records) -> dict:
    from .health import dashboard_health
    try:
        return dashboard_health(cfg, records)
    except Exception:  # noqa: BLE001 — 健康狀態失敗不可讓儀表板整頁掛掉
        log.exception("健康狀態計算失敗")
        return {"ok": False, "problems": ["健康狀態讀取失敗"]}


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
    trend, trend_base = trend_for_range(records, "14d")
    from .htgas import load_read_day_settings, read_day_text
    read_day = load_read_day_settings()
    bills = bill_series(all_htgas_bills(cfg.data_dir), records, "14d", date.today(), read_day.day, read_day.months)
    trend_caption_text = trend_caption(trend_base, bills, read_day_text(read_day))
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
        "trend": trend,
        "bills": bills,
        "trend_range": "14d",
        "trend_caption": trend_caption_text,
        "billing": _billing_with_price_check(points, latest_ok, cfg),
        "htgas": htgas_payload(cfg),
        "gasline": gasline_payload(cfg),
        "health": _health_payload(cfg, records),
        "boost": boost_payload(cfg),
        "records": [{"id": r.id, "time": r.time, "reading": r.reading, "display": r.display, "status": r.status,
                     "source": r.source, "cells": r.cells,
                     "note": r.note, "image": Path(r.image).name if r.image else "",
                     "has_image": bool(record_image(cfg, r)),
                     "edited_at": r.edited_at, "orig_display": orig_display(r),
                     "align_dx": r.align_dx, "align_dy": r.align_dy, "align_score": r.align_score,
                     "align_scale": r.align_scale, "align_method": r.align_method,
                     "align_inliers": r.align_inliers}
                    for r in reversed(records[-RECORD_LIMIT:])],
    }


@dataclass
class Services:
    """儀表板要用到的背景服務。"""
    cfg: Config
    scheduler: object | None = None
    weekly: object | None = None  # Discord 週報（WeeklyReporter）


def _iso(t: datetime | None) -> str | None:
    return t.isoformat(timespec="minutes") if t else None


def settings_payload(sv: Services) -> dict:
    from .scheduler import anchor_hm, _parse_times

    sched = load_section("schedule")
    times = sched.get("daily_times", ["12:00"])
    parsed = _parse_times(times) if times else [(12, 0)]
    h, m = anchor_hm(parsed)
    interval_min = int(sched.get("interval_min", 60))
    now = datetime.now()
    sch_enabled = bool(sched.get("enabled", True))
    next_record = sv.scheduler.next_run(now) if sv.scheduler and getattr(sv.scheduler, "enabled", True) else None
    return {
        "daily_time": f"{h:02d}:{m:02d}",
        "daily_times": times,
        "interval_min": interval_min,
        "schedule_enabled": sch_enabled,
        "next_record": _iso(next_record),
        "discord_ready": bool(sv.weekly and sv.weekly.ready),
        "weekly_enabled": bool(sv.weekly and sv.weekly.ws.enabled),
        "weekly_weekday": sv.weekly.ws.weekday_name if sv.weekly else "",
        "next_weekly": _iso(sv.weekly.next_run(now, h, m)) if sv.weekly and sch_enabled else None,
        "gasline_describe": gasline_payload(sv.cfg)["describe"],
        "gasline_enabled": gasline_payload(sv.cfg)["enabled"],
        "next_gasline": gasline_payload(sv.cfg)["next"],
        "price_per_m3": (b := load_billing()) and b.price,
        "basic_fee_per_month": b and b.basic_fee_per_month,
        "auto_price": auto_price_enabled(),
    }


def orig_display(rec) -> str:
    """第一次手動修正前的度數，給徽章的提示用。"""
    if not rec.edited_at:
        return ""
    if rec.orig_value is None:
        return "" if rec.orig_reading is None else str(rec.orig_reading)
    value = float(rec.orig_value)
    if abs(value - round(value)) < 1e-6:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def record_image(cfg: Config, rec) -> Path | None:
    """這筆讀數留下的整張截圖。路徑不見時，到失敗／可疑資料夾用檔名再找一次。"""
    if not rec.image:
        return None
    path = Path(rec.image)
    if path.is_file():
        return path
    for folder in ("misaligned", "suspect", "pending", "rejected", "unknown", "learned"):
        cand = cfg.data_dir / folder / path.name
        if cand.is_file():
            return cand
    return None


def parse_edit(body: dict) -> tuple[dict | None, str | None]:
    if not body.get("confirm"):
        return None, "請在確認後再送出（JSON 要有 confirm: true）"
    try:
        reading = int(body["reading"])
    except (KeyError, TypeError, ValueError):
        return None, "整數度數要是數字"
    if not 0 <= reading <= 99999:
        return None, "整數度數要在 0～99999"
    decimals = str(body.get("decimals") or "").strip()
    if decimals and (not decimals.isdigit() or len(decimals) > 2):
        return None, "小數最多兩位數字，沒有就留空"
    status = body.get("status")
    if status not in ("ok", "rejected"):
        return None, "狀態只能是 ok 或 rejected"
    return {"reading": reading, "decimals": decimals, "status": status, "learn": bool(body.get("learn"))}, None


def teach_corrected(cfg: Config, rec, reading: int) -> tuple[list[str], str]:
    """用留下的截圖，依修正後的整數學模板。沒圖或位數不合就略過並說明。"""
    from .digits import Templates, meter_gray, save_digit_templates
    image = record_image(cfg, rec)
    if image is None:
        return [], "沒有留下整張截圖，沒有學習模板"
    digits = str(reading)
    n = len(cfg.layout.centers_x)
    if len(digits) != n:
        return [], f"整數要是 {n} 位才學得了模板，這次沒有學"
    try:
        templates = Templates(cfg.templates_dir)
        gray = meter_gray(image, templates, cfg.layout)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        paths = save_digit_templates(
            templates, gray, cfg.layout, digits,
            lambda i, stamp=stamp, rec_id=rec.id: f"edit_{rec_id}_{stamp}_p{i + 1}")
    except Exception as e:  # noqa: BLE001 — 學模板失敗不影響這筆修正已經存好
        return [], f"學習模板失敗：{e}"
    return [p.name for p in paths], ""


def validate_settings(body: dict) -> tuple[dict, str | None]:
    try:
        t = str(body["daily_time"]).strip()
        h, m = (int(x) for x in t.split(":"))
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError
    except (KeyError, ValueError):
        return {}, "參考時間格式要是 HH:MM，例如 12:00"
    try:
        interval = int(body.get("interval_min", 60))
    except (TypeError, ValueError):
        return {}, "間隔要是整數分鐘"
    if interval < 0 or interval > 24 * 60:
        return {}, "間隔要在 0～1440 分鐘之間（0 = 每天只在參考時間讀一次）"
    if 0 < interval < 10:
        return {}, "間隔至少 10 分鐘（截圖可能要 1 分鐘，太密會和上一筆重疊）"
    changes: dict = {"schedule": {"daily_times": [f"{h:02d}:{m:02d}"], "interval_min": interval}}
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
        changes["billing"] = billing
    return changes, None


def create_dashboard(cfg: Config, services: Services | None = None) -> Flask:
    app = Flask(__name__)
    sv = services or Services(cfg=cfg)
    booster = Booster(cfg)
    booster.recover()
    image_dirs = [cfg.data_dir / d for d in ("unknown", "rejected", "pending", "learned", "suspect", "misaligned")]
    cells_dir = cfg.data_dir / "decimal_cells"

    @app.get("/")
    def index():
        """入口：左側選單＋iframe 的外殼頁，預設載入瓦斯表本身（/dashboard）。"""
        return Response(PORTAL_HTML.read_text(encoding="utf-8"), mimetype="text/html")

    @app.get("/dashboard")
    def dashboard_page():
        return Response(HTML.read_text(encoding="utf-8"), mimetype="text/html")

    @app.get("/theme.js")
    def theme_js():
        path = Path(__file__).with_name("theme.js")
        return Response(path.read_text(encoding="utf-8"), mimetype="application/javascript")

    @app.get("/api/portal")
    def portal_links():
        """入口頁側邊選單：家裡其他小幫手（電表、水表…）。url 留空的不列出。"""
        links = load_section("portal").get("links", [])
        out = [{"label": str(l.get("label", "")).strip(),
                "emoji": str(l.get("emoji", "")).strip(),
                "url": str(l.get("url", "")).strip(),
                "new_tab": bool(l.get("new_tab", False))}
               for l in links if str(l.get("url", "")).strip()]
        return jsonify({"links": out})

    @app.get("/api/data")
    def data():
        return jsonify(build_payload(cfg))

    @app.get("/api/trend")
    def trend_api():
        """走勢圖的一個範圍。range=14d|30d|182d|365d|730d|all。不含可疑、誤讀；小數不明時用整數。"""
        key = request.args.get("range", "14d")
        if key not in TREND_RANGES:
            return jsonify({"error": "range 要是 14d、30d、182d、365d、730d 或 all"}), 400
        records = all_records(cfg.data_dir)
        series, base = trend_for_range(records, key)
        from .htgas import load_read_day_settings, read_day_text
        read_day = load_read_day_settings()
        bills = bill_series(all_htgas_bills(cfg.data_dir), records, key, date.today(), read_day.day, read_day.months)
        return jsonify({"range": key, "caption": trend_caption(base, bills, read_day_text(read_day)), "trend": series, "bills": bills})

    @app.post("/api/read-now")
    def read_now():
        out = take_reading(cfg, source="dashboard")
        return jsonify({"status": out.status, "value": out.display, "text": out.text, "problem": out.problem})

    @app.get("/api/boost")
    def boost_status():
        """連續讀取的進度。進行中網頁每 10 秒問一次，比 /api/data 輕。"""
        return jsonify(boost_payload(cfg))

    @app.post("/api/boost")
    def boost_start():
        """開始連續讀取：每分鐘一筆，共 30 筆，最後算小計。進行中再按就多 30 筆，最多 360 筆。"""
        if cfg.decimal is None:
            return jsonify({"error": "config.toml 沒有開啟小數辨識，算不出這麼短時間的用量"}), 400
        if booster.start():
            return jsonify({"ok": True, "planned": booster.shots, "extended": False})
        planned = booster.extend()
        if planned is None:
            return jsonify({"error": f"沒有加：已經排滿 {MAX_SHOTS} 分鐘，或這次正在結束"}), 409
        return jsonify({"ok": True, "planned": planned, "extended": True})

    @app.post("/api/boost/stop")
    def boost_stop():
        """提早結束，已經讀到的照樣算小計。"""
        if not booster.stop():
            return jsonify({"error": "目前沒有在連續讀取"}), 409
        booster.join(60)
        return jsonify({"ok": True})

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
        written = set_status(cfg.data_dir, rec_id, status, "儀表板手動確認正確" if status == "ok" else "儀表板手動標記誤讀")
        log.info("儀表板把讀數 %s（%s）改成 %s", rec.display, rec.time, written)
        status = written
        if status == "rejected":  # 那次自動學的整數樣本也一起刪掉
            stamp = datetime.fromisoformat(rec.time).strftime("%Y%m%d_%H%M%S")
            for f in forget(cfg.templates_dir, stamp):
                log.info("刪掉自動學的樣本 %s", f.relative_to(cfg.templates_dir.parent))
        return jsonify({"ok": True, "status": status})

    @app.patch("/api/records/<int:rec_id>")
    def edit_record_route(rec_id: int):
        """修正一筆舊讀數。JSON 必須帶 confirm: true。可選 learn：用留下的截圖學整數模板。"""
        from .storage import edit_record
        body = request.get_json(silent=True) or {}
        parsed, err = parse_edit(body)
        if err:
            return jsonify({"error": err}), 400
        rec = get_record(cfg.data_dir, rec_id)
        if rec is None:
            return jsonify({"error": "找不到這筆讀數"}), 404
        learned, learn_note = ([], "")
        if parsed["learn"]:
            learned, learn_note = teach_corrected(cfg, rec, parsed["reading"])
        updated = edit_record(cfg.data_dir, rec_id, reading=parsed["reading"],
                              decimals=parsed["decimals"], status=parsed["status"])
        log.info("儀表板修正讀數 %s → %s.%s（%s）", rec_id, parsed["reading"], parsed["decimals"], parsed["status"])
        return jsonify({"ok": True, "display": updated.display if updated else "",
                        "learned": learned, "learn_note": learn_note})

    @app.delete("/api/records/<int:rec_id>")
    def delete_record_route(rec_id: int):
        from .storage import delete_record
        body = request.get_json(silent=True) or {}
        if not body.get("confirm"):
            return jsonify({"error": "請在確認後再送出（JSON 要有 confirm: true）"}), 400
        rec = delete_record(cfg.data_dir, rec_id)
        if rec is None:
            return jsonify({"error": "找不到這筆讀數"}), 404
        stamp = datetime.fromisoformat(rec.time).strftime("%Y%m%d_%H%M%S")
        for f in forget(cfg.templates_dir, stamp):
            log.info("刪掉自動學的樣本 %s", f.relative_to(cfg.templates_dir.parent))
        log.info("儀表板刪掉讀數 %s（%s）", rec.display, rec.time)
        return jsonify({"ok": True})

    @app.post("/api/sanity/scan")
    def sanity_scan():
        """列出（或標成可疑）成功讀數裡倒退、增加過快的。JSON 要有 confirm: true；apply 才會改資料。"""
        from .sanity import find_anomalies, load_sanity
        from .storage import all_records, set_status
        body = request.get_json(silent=True) or {}
        if not body.get("confirm"):
            return jsonify({"error": "請在確認後再送出（JSON 要有 confirm: true）"}), 400
        found = find_anomalies(all_records(cfg.data_dir), load_sanity())
        if body.get("apply"):
            for rec, reason in found:
                if rec.id is not None:
                    set_status(cfg.data_dir, rec.id, "suspect", reason)
            log.info("儀表板把 %d 筆倒退或增加過快的讀數標成可疑", len(found))
        rows = [{"id": rec.id, "time": rec.time, "display": rec.display, "reason": reason} for rec, reason in found]
        return jsonify({"ok": True, "apply": bool(body.get("apply")), "count": len(rows), "rows": rows})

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
        log.info("儀表板修改了設定：%s", changes)
        return jsonify(settings_payload(sv))

    @app.post("/api/report-now")
    def report_now():
        """立即截圖，讀到後發到 Discord。"""
        if not (sv.weekly and sv.weekly.ready):
            return jsonify({"error": "Discord 沒有設定（.env 的 DISCORD_WEBHOOK_URL）"}), 400
        out = take_reading(cfg, source="dashboard")
        if not out.ok:
            label = {"pending": "讀數待確認", "rejected": "判定誤讀", "unknown_digit": "有數字認不出來",
                     "capture_failed": "截圖失敗", "misaligned": "攝影機可能被移動了"}.get(out.status, out.status)
            return jsonify({"error": f"{label}，沒有發出去：{out.display} {out.problem or out.text}".strip()}), 200
        err = sv.weekly.send_reading(out)
        return jsonify({"value": out.display, "discord": "sent" if err is None else err})

    @app.post("/api/gasline/report")
    def gasline_report():
        """立即把最新確認度數送到抄表網頁。body 可帶 dry_run。"""
        from . import gasline as gasline_mod
        body = request.get_json(silent=True) or {}
        dry_run = bool(body.get("dry_run"))
        if gasline_mod.is_running():
            return jsonify({"ok": False, "error": "running", "message": "正在回報，請稍候"}), 200
        result = gasline_mod.submit_and_notify(cfg, dry_run=dry_run, force=True, auto=False)
        return jsonify({
            "ok": result.ok,
            "outcome": result.outcome,
            "error": result.error,
            "message": result.message,
            "confirmation": result.confirmation,
            "reading": result.reading,
            "dump_dir": result.dump_dir,
            "dry_run": result.dry_run,
            "photo_attached": bool(result.photo_data_url_len),
            "photo_data_url_len": result.photo_data_url_len,
        }), 200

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
            value = "" if r.value is None else r.value
            w.writerow([r.time, "" if r.reading is None else r.reading, value, r.status, r.source, r.note, r.image])
        name = f"gas_readings_{date.today():%Y%m%d}.csv"
        return Response("﻿" + buf.getvalue(), mimetype="text/csv",  # BOM 讓 Excel 正確顯示中文
                        headers={"Content-Disposition": f"attachment; filename={name}"})

    return app
