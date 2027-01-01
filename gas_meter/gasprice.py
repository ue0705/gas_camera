"""每天看一次欣泰官網「最新氣費價格」，必要時更新 [billing] 單價。

只解析首頁那張卡片裡的一般／商業用戶單價與生效日。HTML 註解會先拿掉，
避免抓到註解裡的舊價，也不會採用工業用戶價格。

查詢失敗或價格異常時保留舊價。通知狀態寫在 data/gasprice.json，重啟後不會重發。
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import config as config_mod

log = logging.getLogger("gas_bot")

HOME_URL = "https://www.htgas.com.tw/"
TIMEOUT = 20
UA = "Mozilla/5.0 (gas-camera; +https://github.com/ue0705/gas_camera)"
PRICE_MIN = 5.0
PRICE_MAX = 30.0
MAX_CHANGE_RATIO = 0.30
FAIL_ALERT_DAYS = 3
BILL_DIFF_YUAN = 5.0
STATE_NAME = "gasprice.json"

_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_DATE_RE = re.compile(r"自\s*(\d{2,3})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_RESIDENTIAL_RE = re.compile(r"一般[、,，]\s*商業用戶\s*([0-9]+(?:\.[0-9]+)?)\s*元\s*/\s*度")
_CARD_END_RE = re.compile(r"<h2\b", re.I)


class GasPriceError(Exception):
    """抓頁或解析失敗。"""


@dataclass(frozen=True)
class ParsedPrice:
    price: float
    since: date


def strip_html_comments(html: str) -> str:
    return _COMMENT_RE.sub("", html or "")


def parse_latest_price(html: str) -> ParsedPrice:
    """從首頁 HTML 取出一般／商業用戶單價與生效日。輸入可含註解。"""
    text = strip_html_comments(html)
    marker = text.find("最新氣費價格")
    if marker < 0:
        raise GasPriceError("找不到「最新氣費價格」")
    rest = text[marker:]
    nxt = _CARD_END_RE.search(rest, 1)
    card = rest[: nxt.start()] if nxt else rest[:4000]

    date_m = _DATE_RE.search(card)
    if not date_m:
        raise GasPriceError("最新氣費價格卡片沒有生效日")
    roc_year, month, day = (int(date_m.group(i)) for i in (1, 2, 3))
    try:
        since = date(roc_year + 1911, month, day)
    except ValueError as e:
        raise GasPriceError(f"生效日不合理：{e}") from e

    price_m = _RESIDENTIAL_RE.search(card)
    if not price_m:
        raise GasPriceError("最新氣費價格卡片沒有一般、商業用戶單價")
    price = round(float(price_m.group(1)), 2)
    return ParsedPrice(price=price, since=since)


def fetch_homepage(url: str = HOME_URL, timeout: float = TIMEOUT) -> str:
    """抓欣泰官網首頁。一定要帶 timeout。"""
    import requests
    try:
        import certifi
        verify = certifi.where()
    except ImportError:
        verify = True
    resp = requests.get(url, timeout=timeout, headers={"User-Agent": UA}, verify=verify)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or resp.encoding or "utf-8"
    return resp.text


def auto_price_enabled(path: Path | None = None) -> bool:
    """沒寫 auto_price 時預設開，NAS 舊設定檔也能用。"""
    s = config_mod.load_section("billing", path or config_mod.CONFIG_PATH)
    if "auto_price" not in s:
        return True
    value = s.get("auto_price")
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def state_path(data_dir: Path) -> Path:
    return Path(data_dir) / STATE_NAME


def load_state(data_dir: Path) -> dict:
    path = state_path(data_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(data_dir: Path, state: dict) -> None:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    path = state_path(data_dir)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def dashboard_fields(data_dir: Path) -> dict:
    state = load_state(data_dir)
    last_ok = bool(state.get("last_ok"))
    checked = bool(state.get("last_check_at"))
    return {
        "auto_price": auto_price_enabled(),
        "price_checked_at": state.get("last_ok_at") or "",
        "price_check_ok": last_ok if checked else None,
        "price_using_old": bool(checked and not last_ok),
    }


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _webhook() -> str:
    return os.environ.get("DISCORD_WEBHOOK_URL", "").strip()


def _notify(webhook: str, content: str) -> None:
    from .weekly import send_discord
    if not webhook:
        log.warning("%s（沒有 Discord，不發）", content.replace("\n", " "))
        return
    err = send_discord(webhook, content)
    if err:
        log.error("Discord 氣價提醒發送失敗：%s", err)


def _same_price(a: float, b: float) -> bool:
    return abs(round(float(a), 2) - round(float(b), 2)) < 1e-9


def _price_ok(price: float) -> bool:
    return PRICE_MIN <= price <= PRICE_MAX


def _change_too_big(old: float, new: float) -> bool:
    if old <= 0:
        return True
    return abs(new - old) / old > MAX_CHANGE_RATIO + 1e-12


def _fmt_price(price: float) -> str:
    return f"{price:.2f}"


def _record_success(state: dict) -> None:
    now = _now_iso()
    state["last_check_at"] = now
    state["last_ok_at"] = now
    state["last_ok"] = True
    state["last_error"] = ""
    state["fail_streak"] = 0
    state["fail_notified"] = False


def _record_kept_old(state: dict, error: str) -> None:
    """價格異常：沿用舊價。不算連續失敗，也不清掉既有的失敗計數。"""
    state["last_check_at"] = _now_iso()
    state["last_ok"] = False
    state["last_error"] = error


def _record_failure(state: dict, error: str, webhook: str, old_price: float | None) -> None:
    now = _now_iso()
    today = now[:10]
    state["last_check_at"] = now
    state["last_ok"] = False
    state["last_error"] = error
    if state.get("fail_day") != today:
        state["fail_streak"] = int(state.get("fail_streak") or 0) + 1
        state["fail_day"] = today
    streak = int(state.get("fail_streak") or 0)
    if streak >= FAIL_ALERT_DAYS and not state.get("fail_notified"):
        kept = f"{_fmt_price(old_price)} 元/度" if old_price is not None else "原設定"
        _notify(webhook, (
            f"⚠️ 連續 {FAIL_ALERT_DAYS} 天無法從欣泰官網核對瓦斯單價，目前沿用舊價（{kept}）。"
            f"原因：{error}。恢復前不會再重複提醒。"
        ))
        state["fail_notified"] = True


def _notify_bad_price(state: dict, price: float, reason: str, webhook: str, old_price: float) -> None:
    key = f"{price:.2f}"
    seen = list(state.get("notified_bad_prices") or [])
    if key in seen:
        return
    _notify(webhook, (
        f"⚠️ 欣泰官網讀到的單價 {_fmt_price(price)} 元/度{reason}，"
        f"已保留舊價 {_fmt_price(old_price)} 元/度。同一個價格只提醒一次。"
    ))
    seen.append(key)
    state["notified_bad_prices"] = seen


def apply_parsed_price(parsed: ParsedPrice, *, today: date, config_path: Path,
                       state: dict, webhook: str) -> str:
    """依更新規則處理已解析的官網價格。回傳動作名稱，方便測試。"""
    billing = config_mod.load_section("billing", config_path)
    old_price = float(billing.get("price_per_m3", 0) or 0)
    old_since = str(billing.get("price_since", "") or "")

    # 設定已和官網相同：即使單價看起來異常，也視為核對正常。
    if _same_price(old_price, parsed.price):
        _record_success(state)
        return "unchanged"

    if not _price_ok(parsed.price):
        _notify_bad_price(state, parsed.price, "超出合理範圍（5～30 元）", webhook, old_price)
        _record_kept_old(state, f"官網單價 {parsed.price:.2f} 超出合理範圍")
        return "out_of_range"

    if _change_too_big(old_price, parsed.price):
        _notify_bad_price(state, parsed.price, "一次變動超過 30%", webhook, old_price)
        _record_kept_old(state, f"官網單價 {parsed.price:.2f} 一次變動超過 30%")
        return "change_too_big"

    if parsed.since > today:
        _record_success(state)
        state["pending_price"] = parsed.price
        state["pending_since"] = parsed.since.isoformat()
        return "future"

    config_mod.update_config({
        "billing": {
            "price_per_m3": parsed.price,
            "price_since": parsed.since.isoformat(),
        }
    }, path=config_path)
    _record_success(state)
    state.pop("pending_price", None)
    state.pop("pending_since", None)
    notice_key = f"{parsed.price:.2f}@{parsed.since.isoformat()}"
    if state.get("update_notified") != notice_key:
        _notify(webhook, (
            "💰 瓦斯單價已依欣泰官網更新\n"
            f"舊價：{_fmt_price(old_price)} 元/度"
            + (f"（{old_since} 起）" if old_since else "")
            + f"\n新價：{_fmt_price(parsed.price)} 元/度\n"
            f"生效日：{parsed.since.isoformat()}"
        ))
        state["update_notified"] = notice_key
    return "updated"


def check_price(cfg, *, html: str | None = None, today: date | None = None,
                webhook: str | None = None, config_path: Path | None = None,
                fetch=None) -> str:
    """核對一次官網氣價。html / fetch 可注入，測試不必連外網。"""
    today = today or date.today()
    webhook = _webhook() if webhook is None else webhook
    config_path = Path(config_path or config_mod.CONFIG_PATH)
    state = load_state(cfg.data_dir)
    billing = config_mod.load_section("billing", config_path)
    old_price = float(billing.get("price_per_m3", 0) or 0) if billing else None

    if not auto_price_enabled(config_path):
        log.info("官網氣價自動更新已關閉（[billing] auto_price=false）")
        return "disabled"

    try:
        page = html if html is not None else (fetch or fetch_homepage)()
        parsed = parse_latest_price(page)
        action = apply_parsed_price(parsed, today=today, config_path=config_path,
                                    state=state, webhook=webhook)
        state["last_action"] = action
        log.info("官網氣價核對：%s（%s 元/度，生效 %s）", action, parsed.price, parsed.since.isoformat())
        save_state(cfg.data_dir, state)
        return action
    except Exception as e:  # noqa: BLE001 — 排程邊界，不可影響讀表
        error = str(e) or type(e).__name__
        log.warning("官網氣價核對失敗：%s", error)
        _record_failure(state, error, webhook, old_price)
        state["last_action"] = "failed"
        save_state(cfg.data_dir, state)
        return "failed"


def _bill_expected(usage: float, price: float, basic_fee_per_bill: float) -> float:
    return round(usage * price + basic_fee_per_bill, 2)


def check_new_bills(cfg, *, webhook: str | None = None, config_path: Path | None = None) -> list[str]:
    """新一期帳單金額和「度數 × 單價 + 每期基本費」差超過 5 元就提醒一次。舊帳單第一次只建檔、不通知。"""
    from .storage import all_htgas_bills

    webhook = _webhook() if webhook is None else webhook
    config_path = Path(config_path or config_mod.CONFIG_PATH)
    billing_raw = config_mod.load_section("billing", config_path)
    if not billing_raw or not billing_raw.get("enabled", True):
        return []

    price = float(billing_raw.get("price_per_m3", 0) or 0)
    fee_month = float(billing_raw.get("basic_fee_per_month", 0) or 0)
    months = int(billing_raw.get("months_per_bill", 2) or 2)
    basic_bill = fee_month * months

    state = load_state(cfg.data_dir)
    bills = all_htgas_bills(cfg.data_dir)
    seen = list(state.get("seen_bills") or [])
    notified = list(state.get("notified_bills") or [])

    if not state.get("bills_seeded"):
        state["seen_bills"] = [b["ym"] for b in bills]
        state["notified_bills"] = notified
        state["bills_seeded"] = True
        save_state(cfg.data_dir, state)
        log.info("新帳單核對：第一次上線，已有 %d 期舊帳單不通知", len(bills))
        return []

    alerted: list[str] = []
    for bill in bills:
        ym = str(bill.get("ym") or "")
        if not ym or ym in seen:
            continue
        seen.append(ym)
        usage = float(bill.get("usage") or 0)
        amount = float(bill.get("amount") or 0)
        expected = _bill_expected(usage, price, basic_bill)
        diff = round(amount - expected, 2)
        if abs(diff) <= BILL_DIFF_YUAN:
            continue
        if ym in notified:
            continue
        year, month = ym[:4], int(ym[4:] or 0)
        _notify(webhook, (
            f"⚠️ 新一期帳單金額和估算差了 {abs(diff):.0f} 元\n"
            f"期間：{year}/{month}\n"
            f"帳單金額：{amount:.0f} 元\n"
            f"估算：{usage:g} 度 × {_fmt_price(price)} 元 + 基本費 {basic_bill:.0f} 元"
            f" = {expected:.0f} 元\n"
            "期間內若有調價，帳單會依天數加權，本來就可能有差距。"
            "這則只提醒，不會自動改設定。"
        ))
        notified.append(ym)
        alerted.append(ym)

    state["seen_bills"] = seen
    state["notified_bills"] = notified
    save_state(cfg.data_dir, state)
    return alerted


def run_daily(cfg, *, html: str | None = None, today: date | None = None,
              webhook: str | None = None, config_path: Path | None = None,
              fetch=None) -> dict:
    """每天一次：核對官網氣價，再核對新帳單。任何錯誤都吃掉。"""
    result = {"price": "", "bills": []}
    try:
        result["price"] = check_price(cfg, html=html, today=today, webhook=webhook,
                                      config_path=config_path, fetch=fetch)
    except Exception:  # noqa: BLE001
        log.exception("官網氣價查詢未預期的錯誤")
        result["price"] = "failed"
    try:
        result["bills"] = check_new_bills(cfg, webhook=webhook, config_path=config_path)
    except Exception:  # noqa: BLE001
        log.exception("新帳單核對未預期的錯誤")
    return result
