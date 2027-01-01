"""儀表板整體健康狀態：讀表、每日同步、雙月回報。

給 /api/data 的 health 欄位用。還沒跑過的工作、沒啟用的功能都不算失敗。
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .config import Config, load_section
from .storage import Record

DAILY_MAX_AGE = timedelta(hours=26)
READING_MIN_FRESH = timedelta(hours=3)
DAILY_ONCE_FRESH = timedelta(hours=48)

STATUS_LABEL = {
    "ok": "成功",
    "pending": "待確認",
    "suspect": "可疑",
    "misaligned": "沒對齊",
    "rejected": "判定誤讀",
    "unknown_digit": "數字不確定",
    "capture_failed": "截圖失敗",
}

GASPRICE_OK_ACTIONS = frozenset({
    "unchanged", "updated", "future", "out_of_range", "change_too_big", "disabled",
})
GASPRICE_KEPT_OLD_MARKERS = ("超出合理範圍", "一次變動超過 30%")

GASLINE_OUTCOME_LABEL = {
    "not_open": "期間未開",
    "login_failed": "登入失敗",
    "verify_timeout": "手機確認逾時",
    "photo_failed": "照片上傳失敗",
    "form_incomplete": "表單沒填完",
    "failed": "失敗",
}


def parse_time(value: str | None) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def reading_fresh_limit(interval_min: int) -> timedelta:
    """成功讀數多久沒更新就算過期。間隔模式取 2 個週期與 3 小時的較長者。"""
    if interval_min > 0:
        return max(timedelta(minutes=2 * interval_min), READING_MIN_FRESH)
    return DAILY_ONCE_FRESH


def reading_complete(rec: Record) -> bool:
    return rec.status == "ok" and rec.number is not None and not rec.decimals_unknown()


def _age_ok(when: datetime | None, now: datetime, limit: timedelta) -> bool:
    return when is not None and now - when <= limit


def _reading_problems(records: list[Record], *, now: datetime, schedule_enabled: bool,
                      interval_min: int) -> list[str]:
    if not records:
        return []
    latest = records[-1]
    problems: list[str] = []
    if not reading_complete(latest):
        label = STATUS_LABEL.get(latest.status, latest.status)
        problems.append(f"目前度數讀取未成功（{label}）")
    last_ok = next((r for r in reversed(records) if reading_complete(r)), None)
    if last_ok is None:
        return problems
    if schedule_enabled:
        when = parse_time(last_ok.time)
        if when is None or not _age_ok(when, now, reading_fresh_limit(interval_min)):
            problems.append("成功讀數已過期，排程可能沒有讀到")
    return problems


def _daily_job_problem(*, name: str, last_try_at: str, last_ok_at: str, last_ok: bool,
                       last_error: str, now: datetime) -> str | None:
    """尚未跑過（沒有嘗試時間）不算失敗。最近一次要成功，且成功時間不超過約 26 小時。"""
    if not (last_try_at or last_ok_at):
        return None
    if not last_ok:
        detail = (last_error or "").strip()
        return f"{name}失敗" + (f"：{detail}" if detail else "")
    ok_at = parse_time(last_ok_at) or parse_time(last_try_at)
    if not _age_ok(ok_at, now, DAILY_MAX_AGE):
        return f"{name}超過一天沒有成功同步"
    return None


def gasprice_check_ok(state: dict) -> bool:
    """核對成功，或故意沿用舊價，都算正常。"""
    if not state.get("last_check_at"):
        return True
    action = str(state.get("last_action") or "")
    if action in GASPRICE_OK_ACTIONS:
        return True
    if action == "failed":
        return False
    if state.get("last_ok"):
        return True
    err = str(state.get("last_error") or "")
    return any(marker in err for marker in GASPRICE_KEPT_OLD_MARKERS)


def _gasprice_problem(state: dict, *, enabled: bool, now: datetime) -> str | None:
    if not enabled:
        return None
    checked = str(state.get("last_check_at") or "")
    if not checked:
        return None
    if not gasprice_check_ok(state):
        detail = str(state.get("last_error") or "").strip()
        return "每日瓦斯價格更新失敗" + (f"：{detail}" if detail else "")
    when = parse_time(checked)
    if not _age_ok(when, now, DAILY_MAX_AGE):
        return "每日瓦斯價格超過一天沒有核對"
    return None


def _htgas_problem(status: dict, *, enabled: bool, configured: bool, now: datetime) -> str | None:
    if not enabled or not configured:
        return None
    last_try = str(status.get("last_try_at") or "")
    last_ok_at = str(status.get("last_ok_at") or "")
    last_error = str(status.get("last_error") or "")
    last_ok = bool(last_try) and not last_error and bool(last_ok_at)
    return _daily_job_problem(
        name="欣泰帳單歷史", last_try_at=last_try, last_ok_at=last_ok_at,
        last_ok=last_ok, last_error=last_error, now=now,
    )


def _gasline_problem(last: dict | None, *, enabled: bool, configured: bool,
                     period_done: bool) -> str | None:
    if not enabled or not configured or not last:
        return None
    if last.get("dry_run"):
        return None
    if last.get("ok") or period_done:
        return None
    outcome = str(last.get("outcome") or "")
    label = GASLINE_OUTCOME_LABEL.get(outcome, outcome or "失敗")
    message = str(last.get("message") or "").strip()
    detail = message if message and message != label else label
    return f"瓦斯度數回報失敗且尚未補成功（{detail}）"


def evaluate_health(*, now: datetime, records: list[Record],
                    schedule_enabled: bool = True, interval_min: int = 60,
                    htgas_enabled: bool = False, htgas_configured: bool = False,
                    htgas_status: dict | None = None,
                    gasprice_enabled: bool = False, gasprice_state: dict | None = None,
                    gasline_enabled: bool = False, gasline_configured: bool = False,
                    gasline_last: dict | None = None, gasline_period_done: bool = False) -> dict:
    """純判斷：回傳 {ok, problems}。problems 是繁體中文。"""
    problems: list[str] = []
    problems.extend(_reading_problems(
        records, now=now, schedule_enabled=schedule_enabled, interval_min=interval_min))
    htgas = _htgas_problem(htgas_status or {}, enabled=htgas_enabled,
                           configured=htgas_configured, now=now)
    if htgas:
        problems.append(htgas)
    price = _gasprice_problem(gasprice_state or {}, enabled=gasprice_enabled, now=now)
    if price:
        problems.append(price)
    gasline = _gasline_problem(gasline_last, enabled=gasline_enabled,
                               configured=gasline_configured, period_done=gasline_period_done)
    if gasline:
        problems.append(gasline)
    return {"ok": not problems, "problems": problems}


def dashboard_health(cfg: Config, records: list[Record] | None = None,
                     now: datetime | None = None) -> dict:
    """從資料庫與設定組出儀表板用的健康狀態。"""
    from . import gasline as gasline_mod
    from . import htgas as htgas_mod
    from .gasprice import auto_price_enabled, load_state
    from .storage import (all_records, gasline_report_done, htgas_sync_status,
                          last_gasline_real_report)

    now = now or datetime.now()
    records = all_records(cfg.data_dir) if records is None else records
    sched = load_section("schedule")
    htgas = htgas_mod.load_settings()
    gasline = gasline_mod.load_settings()
    last_gasline = last_gasline_real_report(cfg.data_dir)
    period = str((last_gasline or {}).get("period") or "")
    billing = load_section("billing")
    billing_on = bool(billing.get("enabled", True)) if billing else False
    return evaluate_health(
        now=now,
        records=records,
        schedule_enabled=bool(sched.get("enabled", True)),
        interval_min=int(sched.get("interval_min", 60) or 0),
        htgas_enabled=htgas.enabled,
        htgas_configured=htgas.configured,
        htgas_status=htgas_sync_status(cfg.data_dir),
        gasprice_enabled=billing_on and auto_price_enabled(),
        gasprice_state=load_state(cfg.data_dir),
        gasline_enabled=gasline.enabled,
        gasline_configured=gasline.configured,
        gasline_last=last_gasline,
        gasline_period_done=bool(period) and gasline_report_done(cfg.data_dir, period),
    )
