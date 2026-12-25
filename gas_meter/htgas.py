"""欣泰石油氣帳單查詢（https://www.htgas.com.tw/officialweb/OFFICIALWEB/UserQueryQ.aspx）。

流程：開查詢頁拿 cookie + __VIEWSTATE → 向 DataReceiver.ashx 取得 token/tokenC →
抓 CImage.aspx 的驗證碼圖 → 用 ddddocr 辨識 → 送 setData 驗證 →
向 MDSAPI/Proxy.ashx 查詢帳單歷史（JSON）。

參考時間（預設中午）過後呼叫一次，頻率很低（一天一次，最多 5 次重試驗證碼）。每小時讀表不會每個小時都查。
用戶號碼 / 用戶姓名是個資：放在 .env 的 HTGAS_USER_NO / HTGAS_USER_NAME，
不要寫到 config.toml，也不要 log（只 log 遮罩後的版本）。
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

log = logging.getLogger("gas_bot")

BASE = "https://www.htgas.com.tw"
PAGE_URL = f"{BASE}/officialweb/OFFICIALWEB/UserQueryQ.aspx"
SUBMIT_URL = f"{BASE}/officialweb/OFFICIALWEB/MntGrcs_UserInput_Q.aspx"
RECV_URL = f"{BASE}/officialweb/DataReceiver.ashx"
CIMG_URL = f"{BASE}/officialweb/CImage.aspx"
PROXY_URL = f"{BASE}/officialweb/MDSAPI/Proxy.ashx"

# 頁面「確定送出」在 Exists 為真、dataList 是空的時候跳出這句。
# 實測這時 API 的 code 是 00001（msg 寫帳密驗證失敗），不是另一次登入失敗。
NOT_OPEN_MESSAGE = "抱歉，目前非抄表期間，請於抄表日前三天再上網填報度數，謝謝！"

UA = "Mozilla/5.0 (gas-camera; +https://github.com/ue0705/gas_camera)"
TIMEOUT = 20   # 單次 HTTP 請求逾時（秒）
MIN_INTERVAL = 60   # 兩次整個 sync 之間至少間隔幾秒（怕被狂點）
SUBMIT_MIN_INTERVAL = 30   # 兩次送度數之間至少間隔幾秒

# 驗證碼錯誤時 setData 的回應關鍵字（不同版本措辭可能不同，只要出現「驗證碼」+「錯誤」就算）
CAPTCHA_WRONG = re.compile(r"驗證碼.*錯誤")

_viewstate_re = re.compile(r'id="(__VIEWSTATE|__VIEWSTATEGENERATOR|__EVENTVALIDATION)"[^>]*value="([^"]*)"')
_last_sync_ts = 0.0
_sync_lock = threading.Lock()
_last_submit_ts = 0.0
_submit_lock = threading.Lock()


class HtgasError(Exception):
    """查詢失敗。"""


@dataclass(frozen=True)
class HtgasSettings:
    enabled: bool = False
    user_no: str = ""          # 9 碼
    user_name: str = ""
    user_phone: str = ""        # 聯絡電話（自報度數時表單必填）
    addr_contains: str = ""     # 地址片段：送出前先比對欣泰回的地址，避免寫錯用戶號碼卻誤報
    max_retries: int = 5        # 驗證碼最多嘗試幾次

    @property
    def configured(self) -> bool:
        """查帳單需要：用戶號碼 + 戶名。"""
        return bool(self.user_no) and bool(self.user_name)

    @property
    def configured_submit(self) -> bool:
        """送度數需要：用戶號碼 + 戶名 + 電話。"""
        return self.configured and bool(self.user_phone)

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

    @property
    def user_phone_masked(self) -> str:
        s = self.user_phone
        if len(s) < 4:
            return "***"
        return f"{s[:3]}***{s[-3:]}"


@dataclass(frozen=True)
class SubmitDaySettings:
    """哪一天自動送度數：預設雙月（2、4、6、8、10、12 月）的 20 日。"""
    enabled: bool = True
    months: tuple[int, ...] = (2, 4, 6, 8, 10, 12)
    day: int = 20


@dataclass
class SubmitResult:
    ok: bool
    reading: str = ""           # 送出的度數顯示版，例如 "1533"（網站只收整數）
    address_shown: str = ""     # 欣泰 check_new 回的地址（遮罩後；儀表板顯示用）
    captcha_tries: int = 0
    error: str = ""
    message: str = ""           # 繁中友善訊息（Discord / 儀表板用）
    dry_run: bool = False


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
    """從 .env + config.toml 讀取。user_no / user_name / user_phone 一定來自 .env。"""
    from .config import load_section
    s = load_section("htgas")
    enabled = bool(s.get("enabled", True))  # 預設開啟（但沒填帳號就不會真的查）
    max_retries = int(s.get("max_captcha_retries", 5))
    user_no = re.sub(r"\D", "", os.environ.get("HTGAS_USER_NO", ""))
    user_name = os.environ.get("HTGAS_USER_NAME", "").strip()
    user_phone = re.sub(r"\D", "", os.environ.get("HTGAS_USER_PHONE", ""))
    addr_contains = os.environ.get("HTGAS_USER_ADDR_CONTAINS", "").strip()
    if user_no and len(user_no) != 9:
        log.warning("HTGAS_USER_NO 不是 9 碼（%d 碼），忽略", len(user_no))
        user_no = ""
    return HtgasSettings(enabled=enabled, user_no=user_no, user_name=user_name,
                         user_phone=user_phone, addr_contains=addr_contains,
                         max_retries=max(1, min(max_retries, 10)))


def load_submit_day_settings() -> SubmitDaySettings:
    """哪一天自動送度數（config.toml [htgas.submit]）。預設雙月 20 日。"""
    from .config import load_section
    raw = load_section("htgas").get("submit", {})
    enabled = bool(raw.get("enabled", True))
    months = sorted({int(x) for x in raw.get("months", [2, 4, 6, 8, 10, 12])})
    if not months or any(not 1 <= x <= 12 for x in months):
        raise SystemExit("config.toml [htgas.submit] months 要是 1～12 的月份")
    day = int(raw.get("day", 20))
    if not 1 <= day <= 31:
        raise SystemExit("config.toml [htgas.submit] day 要是 1～31")
    return SubmitDaySettings(enabled=enabled, months=tuple(months), day=day)


def is_submit_day(day: date, s: SubmitDaySettings) -> bool:
    """今天是不是抄表日本身（計費用）。設 31 遇到小月用月底。"""
    import calendar
    last_day = calendar.monthrange(day.year, day.month)[1]
    return day.month in s.months and day.day == min(s.day, last_day)


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    month += delta
    while month < 1:
        month += 12
        year -= 1
    while month > 12:
        month -= 12
        year += 1
    return year, month


def nominal_submit_date(day: date, s: SubmitDaySettings) -> date | None:
    """這個日期若落在某個抄表日的前 3 天到後 2 天，回傳那個抄表日。頁面沒有給各戶的抄表日。"""
    if not s.enabled:
        return None
    import calendar
    for delta in (-1, 0, 1):
        year, month = _shift_month(day.year, day.month, delta)
        if month not in s.months:
            continue
        last_day = calendar.monthrange(year, month)[1]
        nominal = date(year, month, min(s.day, last_day))
        if nominal - timedelta(days=3) <= day <= nominal + timedelta(days=2):
            return nominal
    return None


def in_submit_window(day: date, s: SubmitDaySettings) -> bool:
    """抄表日前 3 天到後 2 天。預設抄表日 20 日時，就是 17–22 日。"""
    return nominal_submit_date(day, s) is not None


def submit_period_key(day: date, s: SubmitDaySettings) -> str:
    """這一期的鍵。用抄表日所在的年月，避免 17 日和 20 日被算成兩期。"""
    nominal = nominal_submit_date(day, s)
    anchor = nominal or day
    return f"{anchor.year:04d}-{anchor.month:02d}"


def next_submit_day(today: date, hour: int, minute: int,
                    s: SubmitDaySettings) -> datetime | None:
    """下一次自動送度數的時間（送度數日 + 每日排程時間）。"""
    if not s.enabled:
        return None
    now = datetime.now()
    for i in range(400):
        d = today + timedelta(days=i)
        if is_submit_day(d, s) or in_submit_window(d, s):
            t = datetime(d.year, d.month, d.day, hour, minute)
            if t > now:
                return t
    return None


def _months_text(s: SubmitDaySettings) -> str:
    if sorted(s.months) == [2, 4, 6, 8, 10, 12]:
        return "雙月"
    return "、".join(str(m) for m in s.months) + " 月"


def read_day_text(s: SubmitDaySettings) -> str:
    """暫定的抄表日，例如「雙月 20 日」。是設定值，不是欣泰公布的。"""
    return f"{_months_text(s)} {s.day} 日"


def submit_window_text(s: SubmitDaySettings) -> str:
    """自動試送的日期，例如「雙月 17–22 日」。會跨月時寫成相對天數。"""
    if s.day - 3 >= 1 and s.day + 2 <= 28:
        return f"{_months_text(s)} {s.day - 3}–{s.day + 2} 日"
    return f"{read_day_text(s)}的前 3 天到後 2 天"


def describe_submit_days(s: SubmitDaySettings) -> str:
    return (f"抄表日暫定{read_day_text(s)}（欣泰沒公布確切日期）；{submit_window_text(s)}每天試一次"
            f"（尚未開放就略過，成功才停）")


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


def _submit_form_base(hidden: dict[str, str], user_no: str, user_phone: str, gas_num: str) -> dict[str, str]:
    """自報度數表單每次都帶著的欄位（和查帳單那頁不同：useNo 是單一欄位）。"""
    return {
        "__EVENTTARGET": "",
        "__EVENTARGUMENT": "",
        "__VIEWSTATE": hidden.get("__VIEWSTATE", ""),
        "__VIEWSTATEGENERATOR": hidden.get("__VIEWSTATEGENERATOR", ""),
        "__EVENTVALIDATION": hidden.get("__EVENTVALIDATION", ""),
        "_txtActionType": "",
        "_txtToken": "",
        "_txtTokenC": "",
        "useNo": user_no,
        "phoneNum": user_phone,
        "gasNum": gas_num,
        "_txtImgcode": "",
        "PLN": "0",
    }


def submit_reading(settings: HtgasSettings, reading_int: int,
                   dry_run: bool = False) -> SubmitResult:
    """送欣泰自報度數表單。

    流程：GET 頁 → 驗證碼 → setData → OFFICIAL_SELECT 檢查地址 → OFFICIAL_INSERT 送出。
    dry_run=True：做到檢查地址就停，不呼叫 INSERT，不會真的留度數在欣泰系統。
    settings.addr_contains 有填 → 送出前比對欣泰回的地址必須包含它，不符就當失敗（避免寫錯用戶號碼卻誤報）。
    """
    if not settings.configured_submit:
        return SubmitResult(ok=False, error="not_configured",
                            message="沒設定（.env 的 HTGAS_USER_NO / HTGAS_USER_NAME / HTGAS_USER_PHONE）",
                            dry_run=dry_run)
    if not isinstance(reading_int, int) or reading_int <= 0 or reading_int > 99999:
        return SubmitResult(ok=False, error="bad_reading",
                            message=f"度數 {reading_int} 不合理（要是 1～99999 的整數）",
                            dry_run=dry_run)

    global _last_submit_ts
    with _submit_lock:
        if time.time() - _last_submit_ts < SUBMIT_MIN_INTERVAL:
            return SubmitResult(ok=False, error="rate_limited",
                                message=f"剛才送過了，請等一下再試（兩次至少間隔 {SUBMIT_MIN_INTERVAL} 秒）",
                                dry_run=dry_run)
        _last_submit_ts = time.time()

    try:
        import requests
    except ImportError:
        return SubmitResult(ok=False, error="requests 套件沒裝", dry_run=dry_run)
    try:
        import certifi
        verify = certifi.where()
    except ImportError:
        verify = True

    user_no = settings.user_no
    user_phone = settings.user_phone
    gas_num = str(reading_int)
    log.info("自報度數到欣泰：用戶 %s / %s / 電話 %s / 度數 %s / dry_run=%s",
             settings.user_no_masked, settings.user_name_masked,
             settings.user_phone_masked, gas_num, dry_run)

    sess = requests.Session()
    sess.verify = verify
    sess.headers.update({"User-Agent": UA, "Referer": SUBMIT_URL})

    try:
        html = sess.get(SUBMIT_URL, timeout=TIMEOUT).text
        hidden = _parse_hidden(html)
        if "__VIEWSTATE" not in hidden:
            return SubmitResult(ok=False, error="no_viewstate",
                                message="自報度數頁沒有 __VIEWSTATE，網站結構可能改了",
                                reading=gas_num, dry_run=dry_run)

        for attempt in range(1, settings.max_retries + 1):
            form = _submit_form_base(hidden, user_no, user_phone, gas_num)
            form["_txtActionType"] = "getToken"
            txt = sess.post(RECV_URL, data=form,
                            headers={"Content-Type": "application/x-www-form-urlencoded"},
                            timeout=TIMEOUT).text.strip()
            if "^" not in txt:
                log.warning("自報度數：getToken 回應不是 token（第 %d 次）", attempt)
                continue
            token, token_c = txt.split("^", 1)
            img = sess.get(f"{CIMG_URL}?_txtTokenC={token_c}", timeout=TIMEOUT).content
            captcha = _solve_captcha(img)
            if not captcha:
                log.info("自報度數：驗證碼 OCR 不是 4 碼（第 %d 次），重拿", attempt)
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
                    log.info("自報度數：驗證碼 %s 錯（第 %d 次），再試", captcha, attempt)
                    continue
                return SubmitResult(ok=False, error="setData",
                                    message=f"setData 回應：{resp[:120]}",
                                    captcha_tries=attempt, reading=gas_num, dry_run=dry_run)
            log.info("自報度數：驗證碼過關（第 %d 次），檢查地址", attempt)
            return _check_and_insert(sess, settings, gas_num, attempt, dry_run)

        return SubmitResult(ok=False, error="captcha_failed",
                            message=f"驗證碼試 {settings.max_retries} 次都沒過",
                            captcha_tries=settings.max_retries, reading=gas_num, dry_run=dry_run)
    except Exception as e:  # noqa: BLE001 - 不要讓排程掛掉
        return SubmitResult(ok=False, error=type(e).__name__,
                            message=f"{type(e).__name__}: {e}",
                            reading=gas_num, dry_run=dry_run)


def _classify_check(payload: dict) -> tuple[str, str]:
    """看 OFFICIAL_SELECT 的結果。回傳 (ok / not_open / not_found / bad, 地址)。

    頁面「確定送出」成功回呼裡，Exists 為真且 dataList 是空的，就 alert
    「抱歉，目前非抄表期間…」。瀏覽器實測這時 API 的 code 是 00001。
    請求欄位不改：仍然只有 UCE_APPL_NOX。
    """
    code = str(payload.get("code") or "")
    msg = str(payload.get("msg") or "")
    data = payload.get("data") or []
    row = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    items = row.get("dataList") if isinstance(row, dict) else None
    empty_list = isinstance(row, dict) and row.get("Exists") and not items
    if code == "00001" or empty_list or "非抄表期間" in msg:
        return "not_open", ""
    if isinstance(row, dict) and "Exists" in row and not row.get("Exists"):
        return "not_found", ""
    if code != "00000":
        return "bad", ""
    try:
        return "ok", str(row["dataList"][0].get("UCE_ADDR", "")).strip()
    except (KeyError, IndexError, TypeError, AttributeError):
        return "bad", ""


def _check_and_insert(sess, settings: HtgasSettings, gas_num: str,
                      captcha_tries: int, dry_run: bool) -> SubmitResult:
    """驗證碼過關後：OFFICIAL_SELECT 檢查地址 → （dry_run 或尚未開放時停，否則）OFFICIAL_INSERT 送出。"""
    user_no = settings.user_no
    check_body = {
        "appname": "officialweb", "ws_node": "OFFICIALWEB", "ws_id": "OFFICIAL_SELECT",
        "serviceCode": "officialweb", "nowPage": 0, "pageSize": 5,
        "action": "MntGrcsUserInputACheck_new", "UCE_APPL_NOX": user_no,
    }
    resp = sess.post(PROXY_URL, data={"data": json.dumps(check_body)},
                     headers={"Content-Type": "application/x-www-form-urlencoded"},
                     timeout=TIMEOUT)
    try:
        payload = resp.json()
    except ValueError:
        log.info("自報度數：地址檢查不是 JSON（驗證碼第 %d 次）", captcha_tries)
        return SubmitResult(ok=False, error="check_not_json",
                            message=f"地址檢查回應不是 JSON：{resp.text[:120]}",
                            captcha_tries=captcha_tries, reading=gas_num, dry_run=dry_run)
    kind, address = _classify_check(payload)
    log.info("自報度數：地址檢查 %s code=%s（驗證碼第 %d 次）",
             kind, payload.get("code"), captcha_tries)
    if kind == "not_open":
        log.info("自報度數：尚未開放，不送出（驗證碼第 %d 次過關）", captcha_tries)
        return SubmitResult(ok=False, error="not_open", message=NOT_OPEN_MESSAGE,
                            captcha_tries=captcha_tries, reading=gas_num, dry_run=dry_run)
    if kind == "not_found":
        return SubmitResult(ok=False, error="not_found",
                            message="欣泰找不到這個用戶號碼",
                            captcha_tries=captcha_tries, reading=gas_num, dry_run=dry_run)
    if kind != "ok":
        return SubmitResult(ok=False, error="check_code",
                            message=f"地址檢查失敗 code={payload.get('code')} msg={payload.get('msg', '')[:80]}",
                            captcha_tries=captcha_tries, reading=gas_num, dry_run=dry_run)
    addr_masked = _mask_address(address)

    if settings.addr_contains and settings.addr_contains not in address:
        return SubmitResult(ok=False, error="addr_mismatch",
                            message=f"欣泰回的地址 '{addr_masked}' 不含 HTGAS_USER_ADDR_CONTAINS 片段，為安全起見不送出",
                            captcha_tries=captcha_tries, reading=gas_num,
                            address_shown=addr_masked, dry_run=dry_run)

    if dry_run:
        log.info("自報度數 dry_run：地址檢查通過（%s），不送出（驗證碼第 %d 次）",
                 addr_masked, captcha_tries)
        return SubmitResult(ok=True, reading=gas_num, address_shown=addr_masked,
                            captcha_tries=captcha_tries, dry_run=True,
                            message=f"試跑成功：欣泰回地址 {addr_masked}，度數 {gas_num} m³ 未送出")

    insert_body = {
        "appname": "officialweb", "ws_node": "OFFICIALWEB", "ws_id": "OFFICIAL_INSERT",
        "serviceCode": "officialweb", "nowPage": 0, "pageSize": 5,
        "action": "MntGrcsUserInputA", "UCE_APPL_NOX": user_no,
        "txtUSE_PHONE": settings.user_phone, "txtUCE_COLT_PNT": gas_num,
    }
    resp = sess.post(PROXY_URL, data={"data": json.dumps(insert_body)},
                     headers={"Content-Type": "application/x-www-form-urlencoded"},
                     timeout=TIMEOUT)
    try:
        payload = resp.json()
    except ValueError:
        return SubmitResult(ok=False, error="insert_not_json",
                            message=f"送出回應不是 JSON：{resp.text[:120]}",
                            captcha_tries=captcha_tries, reading=gas_num,
                            address_shown=addr_masked, dry_run=False)
    if payload.get("code") != "00000":
        return SubmitResult(ok=False, error="insert_code",
                            message=f"送出失敗 code={payload.get('code')} msg={payload.get('msg', '')[:80]}",
                            captcha_tries=captcha_tries, reading=gas_num,
                            address_shown=addr_masked, dry_run=False)
    log.info("自報度數：✅ %s m³ 已送到欣泰（地址 %s；驗證碼第 %d 次過關）",
             gas_num, addr_masked, captcha_tries)
    return SubmitResult(ok=True, reading=gas_num, address_shown=addr_masked,
                        captcha_tries=captcha_tries, dry_run=False,
                        message=f"已送出 {gas_num} m³ 到欣泰（地址 {addr_masked}）")


def _mask_address(addr: str) -> str:
    """地址遮罩：只留行政區 + 路名前幾個字，門牌號改成 ◎◎。"""
    if not addr:
        return "（無地址）"
    import re as _re
    return _re.sub(r"\d+", "◎", addr)


def run_submit(cfg, reading_int: int, dry_run: bool = False,
               period_key: str | None = None) -> SubmitResult:
    """排程和儀表板按鈕的入口：讀設定 → 送出 → 寫 DB → 回傳結果。
    period_key 例如 '2026-12'，有填時會檢查「本期是否已經送過」避免重複送。
    """
    from .storage import htgas_submit_done, record_htgas_submit
    settings = load_settings()
    if not settings.enabled:
        return SubmitResult(ok=False, error="disabled",
                            message="欣泰功能已關閉（config.toml [htgas] enabled=false）",
                            dry_run=dry_run)
    if not dry_run and period_key and htgas_submit_done(cfg.data_dir, period_key):
        return SubmitResult(ok=False, error="already_submitted",
                            message=f"{period_key} 這一期已經送過了，不重複送",
                            dry_run=False)

    try:
        result = submit_reading(settings, reading_int, dry_run=dry_run)
    except Exception as e:  # noqa: BLE001 — 這裡是排程邊界
        log.exception("自報度數未預期的錯誤")
        result = SubmitResult(ok=False, error=type(e).__name__,
                              message=f"{type(e).__name__}: {e}",
                              reading=str(reading_int), dry_run=dry_run)

    if not dry_run:
        record_htgas_submit(cfg.data_dir, period_key or "", reading_int,
                            result.ok, result.error, result.message,
                            result.address_shown, result.captcha_tries)
    return result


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
