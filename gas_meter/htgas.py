"""欣泰石油氣帳單查詢（https://www.htgas.com.tw/officialweb/OFFICIALWEB/UserQueryQ.aspx）。

流程：開查詢頁拿 cookie + __VIEWSTATE → 向 DataReceiver.ashx 取得 token/tokenC →
抓 CImage.aspx 的驗證碼圖 → 用 ddddocr 辨識 → 送 setData 驗證 →
向 MDSAPI/Proxy.ashx 查詢帳單歷史（JSON）。

參考時間（預設中午）過後呼叫一次，頻率很低（一天一次，最多 5 次重試驗證碼）。每小時讀表不會每個小時都查。
用戶號碼 / 用戶姓名是個資：放在 .env 的 HTGAS_USER_NO / HTGAS_USER_NAME，
不要寫到 config.toml，也不要 log（只 log 遮罩後的版本）。
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date

log = logging.getLogger("gas_bot")

BASE = "https://www.htgas.com.tw"
PAGE_URL = f"{BASE}/officialweb/OFFICIALWEB/UserQueryQ.aspx"
RECV_URL = f"{BASE}/officialweb/DataReceiver.ashx"
CIMG_URL = f"{BASE}/officialweb/CImage.aspx"
PROXY_URL = f"{BASE}/officialweb/MDSAPI/Proxy.ashx"

UA = "Mozilla/5.0 (gas-camera; +https://github.com/ue0705/gas_camera)"
TIMEOUT = 20   # 單次 HTTP 請求逾時（秒）
MIN_INTERVAL = 60   # 兩次整個 sync 之間至少間隔幾秒（怕被狂點）

# 驗證碼錯誤時 setData 的回應關鍵字（不同版本措辭可能不同，只要出現「驗證碼」+「錯誤」就算）
CAPTCHA_WRONG = re.compile(r"驗證碼.*錯誤")

_viewstate_re = re.compile(r'id="(__VIEWSTATE|__VIEWSTATEGENERATOR|__EVENTVALIDATION)"[^>]*value="([^"]*)"')
_last_sync_ts = 0.0
_sync_lock = threading.Lock()


class HtgasError(Exception):
    """查詢失敗。"""


@dataclass(frozen=True)
class HtgasSettings:
    enabled: bool = False
    user_no: str = ""          # 9 碼
    user_name: str = ""
    max_retries: int = 5        # 驗證碼最多嘗試幾次

    @property
    def configured(self) -> bool:
        """查帳單需要：用戶號碼 + 戶名。"""
        return bool(self.user_no) and bool(self.user_name)

    @property
    def user_no_masked(self) -> str:
        """用戶號碼遮罩版，例如 09002**13。日誌和儀表板都用這個。"""
        s = self.user_no
        if len(s) < 5:
            return "***"
        return f"{s[:5]}**{s[-2:]}"

    @property
    def user_name_masked(self) -> str:
        s = self.user_name
        if not s:
            return "***"
        return s[0] + "*" * (len(s) - 1)


@dataclass(frozen=True)
class ReadDaySettings:
    """抄表日：預設雙月（2、4、6、8、10、12 月）的 20 日。用來分計費期間和標帳單的抄表日期。"""
    months: tuple[int, ...] = (2, 4, 6, 8, 10, 12)
    day: int = 20


@dataclass(frozen=True)
class Bill:
    """一筆帳單歷史。欄位對應欣泰 MDSAPI 回傳的 JSON。"""
    ym: str            # 收據年月份 YYYYMM，例如 "202611"
    pointer: float     # 指針度數
    usage: float       # 計費度數
    amount: float      # 總金額
    status: str        # 狀態，例如 "已繳" / "未繳"


@dataclass
class SyncResult:
    ok: bool
    bills: list[Bill] = field(default_factory=list)
    captcha_tries: int = 0
    error: str = ""      # 遇到錯誤時填，給儀表板和 log 看（不含敏感資料）


def load_settings() -> HtgasSettings:
    """從 .env + config.toml 讀取。user_no / user_name 一定來自 .env。"""
    from .config import load_section
    s = load_section("htgas")
    enabled = bool(s.get("enabled", True))  # 預設開啟（但沒填帳號就不會真的查）
    max_retries = int(s.get("max_captcha_retries", 5))
    user_no = re.sub(r"\D", "", os.environ.get("HTGAS_USER_NO", ""))
    user_name = os.environ.get("HTGAS_USER_NAME", "").strip()
    if user_no and len(user_no) != 9:
        log.warning("HTGAS_USER_NO 不是 9 碼（%d 碼），忽略", len(user_no))
        user_no = ""
    return HtgasSettings(enabled=enabled, user_no=user_no, user_name=user_name,
                         max_retries=max(1, min(max_retries, 10)))


def load_read_day_settings() -> ReadDaySettings:
    """抄表日是哪一天（config.toml [htgas.read_day]）。預設雙月 20 日。"""
    from .config import load_section
    raw = load_section("htgas").get("read_day", {})
    months = sorted({int(x) for x in raw.get("months", [2, 4, 6, 8, 10, 12])})
    if not months or any(not 1 <= x <= 12 for x in months):
        raise SystemExit("config.toml [htgas.read_day] months 要是 1～12 的月份")
    day = int(raw.get("day", 20))
    if not 1 <= day <= 31:
        raise SystemExit("config.toml [htgas.read_day] day 要是 1～31")
    return ReadDaySettings(months=tuple(months), day=day)


def is_read_day(day: date, s: ReadDaySettings) -> bool:
    """這天是不是抄表日。設 31 遇到小月用月底。"""
    last_day = calendar.monthrange(day.year, day.month)[1]
    return day.month in s.months and day.day == min(s.day, last_day)


def read_day_text(s: ReadDaySettings) -> str:
    """暫定的抄表日，例如「雙月 20 日」。是設定值，不是欣泰公布的。"""
    months = "雙月" if sorted(s.months) == [2, 4, 6, 8, 10, 12] else "、".join(str(m) for m in s.months) + " 月"
    return f"{months} {s.day} 日"


def _parse_hidden(html: str) -> dict[str, str]:
    return {name: value for name, value in _viewstate_re.findall(html)}


def _solve_captcha(image_bytes: bytes) -> str:
    """用 ddddocr 認 4 碼數字；遇到不是 4 碼的回空字串（呼叫端會直接重拿）。"""
    import ddddocr    # lazy import：測試時可以 monkeypatch
    ocr = _get_ocr()
    raw = ocr.classification(image_bytes)
    digits = re.sub(r"\D", "", raw or "")
    return digits if len(digits) == 4 else ""


_ocr_singleton = None
_ocr_lock = threading.Lock()


def _get_ocr():
    """ddddocr 模型只載入一次（約 100 MB 的 onnx）。"""
    global _ocr_singleton
    with _ocr_lock:
        if _ocr_singleton is None:
            import ddddocr
            _ocr_singleton = ddddocr.DdddOcr(show_ad=False)
        return _ocr_singleton


def sync_bills(settings: HtgasSettings) -> SyncResult:
    """執行一次完整的查詢。回傳帳單清單（最新的在前）或錯誤。

    沒設定帳號 → 回 ok=False, error="not_configured"。
    呼叫太頻繁（< MIN_INTERVAL 秒）→ 回 ok=False, error="rate_limited"。
    """
    if not settings.configured:
        return SyncResult(ok=False, error="not_configured")

    global _last_sync_ts
    with _sync_lock:
        if time.time() - _last_sync_ts < MIN_INTERVAL:
            return SyncResult(ok=False, error="rate_limited")
        _last_sync_ts = time.time()

    try:
        import requests
    except ImportError:
        return SyncResult(ok=False, error="requests 套件沒裝（需要 pip install requests）")
    try:
        import certifi
        verify = certifi.where()
    except ImportError:
        verify = True

    user_no = settings.user_no
    user_name = settings.user_name
    log.info("查欣泰帳單：用戶 %s / %s", settings.user_no_masked, settings.user_name_masked)

    sess = requests.Session()
    sess.verify = verify
    sess.headers.update({"User-Agent": UA, "Referer": PAGE_URL})

    try:
        html = sess.get(PAGE_URL, timeout=TIMEOUT).text
        hidden = _parse_hidden(html)
        if "__VIEWSTATE" not in hidden:
            return SyncResult(ok=False, error="查詢頁沒有 __VIEWSTATE，網站結構可能改了")

        for attempt in range(1, settings.max_retries + 1):
            form = _form_base(hidden, user_no, user_name)
            form["_txtActionType"] = "getToken"
            txt = sess.post(RECV_URL, data=form,
                            headers={"Content-Type": "application/x-www-form-urlencoded"},
                            timeout=TIMEOUT).text.strip()
            if "^" not in txt:
                log.warning("欣泰：getToken 回應不是 token（第 %d 次）", attempt)
                continue
            token, token_c = txt.split("^", 1)
            img = sess.get(f"{CIMG_URL}?_txtTokenC={token_c}", timeout=TIMEOUT).content
            captcha = _solve_captcha(img)
            if not captcha:
                log.info("欣泰：驗證碼 OCR 不是 4 碼（第 %d 次），重拿", attempt)
                continue

            form["_txtActionType"] = "setData"
            form["_txtToken"] = token
            form["_txtTokenC"] = token_c
            form["_txtImgcode"] = captcha
            resp = sess.post(RECV_URL, data=form,
                             headers={"Content-Type": "application/x-www-form-urlencoded"},
                             timeout=TIMEOUT).text.strip()
            if resp != "ok":
                if CAPTCHA_WRONG.search(resp):
                    log.info("欣泰：驗證碼 %s 錯（第 %d 次），再試", captcha, attempt)
                    continue
                return SyncResult(ok=False, captcha_tries=attempt,
                                  error=f"setData 回應: {resp[:100]}")
            log.info("欣泰：驗證碼過關（第 %d 次）", attempt)
            return _query(sess, user_no, user_name, attempt)

        return SyncResult(ok=False, captcha_tries=settings.max_retries,
                          error=f"驗證碼試 {settings.max_retries} 次都沒過")
    except Exception as e:  # noqa: BLE001 - 不要讓排程掛掉
        return SyncResult(ok=False, error=f"{type(e).__name__}: {e}")


def _form_base(hidden: dict[str, str], user_no: str, user_name: str) -> dict[str, str]:
    """送出時每次都帶著的欄位。"""
    form = {
        "__VIEWSTATE": hidden.get("__VIEWSTATE", ""),
        "__VIEWSTATEGENERATOR": hidden.get("__VIEWSTATEGENERATOR", ""),
        "__EVENTVALIDATION": hidden.get("__EVENTVALIDATION", ""),
        "_txtActionType": "",
        "_txtToken": "",
        "_txtTokenC": "",
        "PLN": "0",
        "useName": user_name,
        "_txtImgcode": "",
    }
    for k in range(9):
        form[f"useNo{k + 1}"] = user_no[k] if k < len(user_no) else ""
    return form


def _query(sess, user_no: str, user_name: str, tries: int) -> SyncResult:
    body = {
        "appname": "officialweb", "ws_node": "OFFICIALWEB", "ws_id": "OFFICIAL_SELECT",
        "serviceCode": "officialweb", "nowPage": 0, "pageSize": 5,
        "action": "UserQueryQ",
        "USERDIS": user_no[:2], "USERSNO": user_no[2:], "USERNAME": user_name,
    }
    resp = sess.post(PROXY_URL, data={"data": json.dumps(body)},
                     headers={"Content-Type": "application/x-www-form-urlencoded"},
                     timeout=TIMEOUT)
    try:
        payload = resp.json()
    except ValueError:
        return SyncResult(ok=False, captcha_tries=tries,
                          error=f"MDSAPI 回應不是 JSON: {resp.text[:120]}")
    if payload.get("code") != "00000":
        return SyncResult(ok=False, captcha_tries=tries,
                          error=f"MDSAPI code={payload.get('code')} msg={payload.get('msg', '')[:80]}")
    data = payload.get("data") or [{}]
    first = data[0] if data else {}
    if first.get("Exists_Name_No") is False:
        return SyncResult(ok=False, captcha_tries=tries,
                          error="用戶號碼或姓名有誤（欣泰回 Exists_Name_No=false）")
    bills = [_parse_bill(row) for row in (first.get("history") or [])]
    bills = [b for b in bills if b is not None]
    bills.sort(key=lambda b: b.ym, reverse=True)
    return SyncResult(ok=True, bills=bills, captcha_tries=tries)


def _parse_bill(row: dict) -> Bill | None:
    """欣泰回傳的欄位有時是字串、有時含空白；寬鬆解析。"""
    try:
        ym = str(row.get("RPR_BILL_YMX", "")).strip()
        if not re.fullmatch(r"\d{6}", ym):
            return None
        return Bill(
            ym=ym,
            pointer=_to_float(row.get("UCD_COLT_PNT")),
            usage=_to_float(row.get("RPR_RBLL_DRG")),
            amount=_to_float(row.get("RPR_FEE_ALL")),
            status=str(row.get("RPR_STATUS", "")).strip(),
        )
    except (TypeError, ValueError):
        return None


def _to_float(v) -> float:
    if v is None or v == "":
        return 0.0
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def run_sync(cfg) -> SyncResult:
    """排程和 CLI 的入口：讀設定 → 查詢 → 寫 DB → 回傳結果。
    沒設定帳號就只 log 一行，不算錯誤。排程執行緒呼叫，不要 raise 出去。"""
    from .storage import record_htgas_sync, upsert_htgas_bills
    settings = load_settings()
    if not settings.enabled:
        log.info("欣泰帳單查詢已關閉（config.toml [htgas] enabled=false）")
        return SyncResult(ok=False, error="disabled")
    if not settings.configured:
        log.info("欣泰帳單查詢沒設帳號（.env 的 HTGAS_USER_NO/HTGAS_USER_NAME），略過")
        return SyncResult(ok=False, error="not_configured")

    try:
        result = sync_bills(settings)
    except Exception as e:  # noqa: BLE001 - 這裡是排程邊界
        log.exception("欣泰查詢未預期的錯誤")
        result = SyncResult(ok=False, error=f"{type(e).__name__}: {e}")

    if result.error in ("rate_limited", "not_configured", "disabled"):
        return result

    if result.ok:
        added, updated = upsert_htgas_bills(cfg.data_dir, result.bills)
        log.info("欣泰帳單：共 %d 期（+%d 新、%d 更新；驗證碼第 %d 次過關）",
                 len(result.bills), added, updated, result.captcha_tries)
    else:
        log.warning("欣泰帳單查詢失敗：%s（驗證碼試了 %d 次）", result.error, result.captcha_tries)

    record_htgas_sync(cfg.data_dir, result.ok, result.error, result.captcha_tries)
    return result
