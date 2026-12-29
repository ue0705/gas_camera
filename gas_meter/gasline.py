"""雙月瓦斯度數自動回報：用無頭瀏覽器登入 LINE，把最新確認的整數度數填到抄表網頁。

網站要先走 LINE Login（access.line.me），登入頁是 JavaScript，所以用 Playwright + Chromium。
帳密放在 .env 的 GASLINE_LINE_EMAIL / GASLINE_LINE_PASSWORD，不要寫進設定檔、也不要 log。
網址、月份、日期、時刻在 config.toml 的 [gasline]。NAS 的設定檔不會被部署覆蓋；
沒有這個區段時用這裡的預設（網址空白 = 還沒設定，功能閒置）。

手動：
  python -m gas_meter gasline-report --dry-run   # 登入、填表、截圖，不送出
  python -m gas_meter gasline-report            # 真的送出
每一步的截圖和 HTML 存在 data/gasline/<時間>/，方便對選擇器。
瀏覽器登入狀態存在 data/gasline/profile/，下次重用。
"""

from __future__ import annotations

import calendar
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger("gas_bot")

DEFAULT_MONTHS = (2, 4, 6, 8, 10, 12)
DEFAULT_DAY = 28
DEFAULT_TIME = "12:00"
MIN_INTERVAL = 30          # 兩次真的開瀏覽器之間至少隔幾秒
LOGIN_TIMEOUT_MS = 45_000
NAV_TIMEOUT_MS = 45_000

# 結果分類用的關鍵字（頁面文字）。順序：先認「期間未開 / 已回報」，再認成功，最後才當失敗。
NOT_OPEN_MARKERS = (
    "非抄表期間", "尚未開放", "非回報期間", "不在開放", "未開放填報", "非填報期間",
    "尚未開始", "已截止", "逾期", "不在抄表", "非申報期間", "未到填報",
)
ALREADY_MARKERS = (
    "已回報", "已經回報", "已填報", "已經填報", "重複回報", "本期已", "已完成回報",
)
SUCCESS_MARKERS = (
    "回報成功", "填報成功", "送出成功", "提交成功", "已收到", "謝謝您的填報",
    "感謝您的回報", "回報完成", "填報完成", "資料已送出", "已成功",
    "新增成功", "儲存成功", "完成回報",
)
FAIL_MARKERS = (
    "請填入必要欄位", "請填入手機", "請填入地址", "請填入瓦斯表度數",
    "失敗", "錯誤", "無法",
)
PHOTO_WAIT_MS = 20_000
LOGIN_FAIL_MARKERS = (
    "密碼錯誤", "帳號或密碼", "電子郵件或密碼", "incorrect password", "invalid password",
    "login failed", "無法登入", "登入失敗",
)
VERIFY_MARKERS = (
    "pin-code", "pincode", "驗證碼", "認證碼", "在手機上確認", "LINE 應用程式",
    "mdmn06number", "mdmn06digitcode",
)

READING_HINTS = (
    "度數", "reading", "gasnum", "gas_num", "meter", "pointer", "指針", "瓦斯",
    "degree", "usage", "inputgas", "txtgas", "gasvalue",
)
SUBMIT_HINTS = (
    "送出", "確認", "提交", "回報", "填報", "確定", "submit", "send", "save",
)
SKIP_INPUT_TYPES = {"hidden", "submit", "button", "checkbox", "radio", "file", "image", "reset"}

_run_lock = threading.Lock()
_last_run_ts = 0.0
_running = False


class GaslineError(Exception):
    """回報流程失敗。"""


@dataclass(frozen=True)
class GaslineSettings:
    enabled: bool = True
    url: str = ""
    months: tuple[int, ...] = DEFAULT_MONTHS
    day: int = DEFAULT_DAY
    time: str = DEFAULT_TIME
    retries: int = 3                 # 回報日當天最多嘗試幾次（含第一次）
    verify_wait_sec: int = 180       # LINE 要在手機上確認時最多等幾秒
    email: str = ""
    password: str = ""

    @property
    def hour_minute(self) -> tuple[int, int]:
        h, m = self.time.split(":")
        return int(h), int(m)

    @property
    def configured(self) -> bool:
        return bool(self.url) and bool(self.email) and bool(self.password)

    @property
    def email_masked(self) -> str:
        s = self.email
        if not s:
            return ""
        if "@" not in s:
            return s[0] + "***"
        name, _, domain = s.partition("@")
        shown = (name[0] + "***") if name else "***"
        return f"{shown}@{domain}"


@dataclass
class ReportResult:
    ok: bool
    outcome: str
    message: str
    reading: int | None = None
    confirmation: str = ""
    dry_run: bool = False
    dump_dir: str = ""
    verify_code: str = ""
    error: str = ""
    photo_path: str = ""
    photo_data_url_len: int = 0


@dataclass
class FieldHint:
    tag: str
    type: str = ""
    name: str = ""
    id: str = ""
    placeholder: str = ""
    label: str = ""
    value: str = ""
    text: str = ""

    def blob(self) -> str:
        return " ".join((self.tag, self.type, self.name, self.id, self.placeholder,
                         self.label, self.value, self.text)).lower()


def load_settings() -> GaslineSettings:
    """讀 [gasline] + .env。沒有區段時用預設；帳密只從環境變數來。"""
    from dotenv import load_dotenv
    from .config import PROJECT_DIR, load_section

    load_dotenv(PROJECT_DIR / ".env")
    try:
        raw = load_section("gasline")
    except FileNotFoundError:
        raw = {}
    months = tuple(sorted({int(x) for x in raw.get("months", list(DEFAULT_MONTHS))}))
    if not months or any(not 1 <= x <= 12 for x in months):
        raise SystemExit("config.toml [gasline] months 要是 1～12 的月份")
    day = int(raw.get("day", DEFAULT_DAY))
    if not 1 <= day <= 31:
        raise SystemExit("config.toml [gasline] day 要是 1～31")
    clock = str(raw.get("time", DEFAULT_TIME)).strip() or DEFAULT_TIME
    if not re.fullmatch(r"\d{1,2}:\d{2}", clock):
        raise SystemExit("config.toml [gasline] time 要像 12:00")
    hh, mm = (int(x) for x in clock.split(":"))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise SystemExit("config.toml [gasline] time 要是有效的時刻")
    retries = max(1, min(int(raw.get("retries", 3)), 8))
    wait = max(30, min(int(raw.get("verify_wait_sec", 180)), 600))
    url = str(raw.get("url", "")).strip()
    return GaslineSettings(
        enabled=bool(raw.get("enabled", True)),
        url=url,
        months=months,
        day=day,
        time=f"{hh:02d}:{mm:02d}",
        retries=retries,
        verify_wait_sec=wait,
        email=os.environ.get("GASLINE_LINE_EMAIL", "").strip(),
        password=os.environ.get("GASLINE_LINE_PASSWORD", "").strip(),
    )


def is_report_day(day: date, s: GaslineSettings) -> bool:
    """這天是不是回報日。設 31 遇到小月用月底。"""
    last = calendar.monthrange(day.year, day.month)[1]
    return day.month in s.months and day.day == min(s.day, last)


def period_key(day: date, s: GaslineSettings) -> str:
    """這一期的鍵：回報日所在的年月。非回報月回傳空字串。"""
    if day.month not in s.months:
        return ""
    return f"{day.year:04d}-{day.month:02d}"


def report_day_text(s: GaslineSettings) -> str:
    months = "雙月" if tuple(sorted(s.months)) == DEFAULT_MONTHS else "、".join(str(m) for m in s.months) + " 月"
    return f"{months} {s.day} 日 {s.time}"


def next_report_at(now: datetime, s: GaslineSettings) -> datetime | None:
    if not s.enabled:
        return None
    h, m = s.hour_minute
    for i in range(0, 400):
        d = now.date() + timedelta(days=i)
        if not is_report_day(d, s):
            continue
        t = datetime(d.year, d.month, d.day, h, m)
        if t > now:
            return t
    return None


def reached_report_time(slot_start: datetime, s: GaslineSettings) -> bool:
    h, m = s.hour_minute
    anchor = slot_start.replace(hour=h, minute=m, second=0, microsecond=0)
    return slot_start >= anchor


def plan_auto_report(*, settings: GaslineSettings, slot_start: datetime,
                     already_done: bool, attempts_today: int,
                     last_attempt_at: str = "", running: bool = False) -> str:
    """排程讀完後要不要自動回報。回傳 attempt 或略過原因。"""
    if not settings.enabled:
        return "disabled"
    if not settings.configured:
        return "not_configured"
    today = slot_start.date()
    if not is_report_day(today, settings):
        return "not_report_day"
    if not reached_report_time(slot_start, settings):
        return "before_time"
    if already_done:
        return "already_done"
    if running:
        return "running"
    if attempts_today >= settings.retries:
        return "retries_exhausted"
    if last_attempt_at:
        try:
            last = datetime.fromisoformat(last_attempt_at)
        except ValueError:
            last = None
        if last is not None and last.date() == today and last >= slot_start:
            return "already_tried_slot"
    return "attempt"


def classify_page(text: str, url: str = "") -> str:
    """依頁面文字判斷結果。回傳 success / already / not_open / login_failed / verify / unknown。"""
    blob = f"{text or ''} {url or ''}".lower()
    raw = text or ""
    if any(m.lower() in blob or m in raw for m in NOT_OPEN_MARKERS):
        return "not_open"
    if any(m.lower() in blob or m in raw for m in ALREADY_MARKERS):
        return "already"
    if any(m.lower() in blob or m in raw for m in SUCCESS_MARKERS):
        return "success"
    if any(m.lower() in blob or m in raw for m in LOGIN_FAIL_MARKERS):
        return "login_failed"
    if any(m.lower() in blob or m in raw for m in FAIL_MARKERS):
        return "failed"
    if any(m.lower() in blob or m in raw for m in VERIFY_MARKERS):
        return "verify"
    host = urlparse(url).netloc.lower() if url else ""
    if "access.line.me" in host:
        return "login"
    return "unknown"


def extract_verify_code(text: str) -> str:
    """從 LINE 驗證畫面抓出要在手機上確認的數字。找不到回空字串。"""
    if not text:
        return ""
    # 畫面上通常是獨立的 2～8 位數字
    found = re.findall(r"(?<!\d)(\d{2,8})(?!\d)", text)
    # 排除年份、電話那種太長或明顯不是驗證碼的
    codes = [c for c in found if 2 <= len(c) <= 8 and c not in {"2024", "2025", "2026", "2027"}]
    if not codes:
        return ""
    # 驗證碼區塊常是 4 或 6 位；取最常見長度，否則取第一個
    for n in (4, 6, 2, 8, 3, 5, 7):
        hit = [c for c in codes if len(c) == n]
        if hit:
            return hit[0]
    return codes[0]


def pick_reading_field(fields: list[FieldHint]) -> FieldHint | None:
    """從表單欄位裡挑最像「度數」的那一個。"""
    scored: list[tuple[int, FieldHint]] = []
    visibles = []
    for f in fields:
        if f.tag != "input" and f.tag != "textarea":
            continue
        typ = (f.type or "text").lower()
        if typ in SKIP_INPUT_TYPES or typ == "password":
            continue
        visibles.append(f)
        blob = f.blob()
        score = 0
        if any(h in blob for h in READING_HINTS):
            score += 5
        if typ in {"number", "tel"}:
            score += 3
        if typ in {"text", ""}:
            score += 1
        if score:
            scored.append((score, f))
    if scored:
        scored.sort(key=lambda x: -x[0])
        return scored[0][1]
    # 只剩一個看得到的文字 / 數字欄，就當它是度數
    plain = [f for f in visibles if (f.type or "text").lower() in {"text", "number", "tel", ""}]
    if len(plain) == 1:
        return plain[0]
    return None


def pick_submit_control(fields: list[FieldHint]) -> FieldHint | None:
    scored: list[tuple[int, FieldHint]] = []
    for f in fields:
        typ = (f.type or "").lower()
        blob = f.blob()
        is_btn = f.tag in {"button", "a"} or typ in {"submit", "button", "image"}
        if not is_btn and f.tag != "input":
            continue
        score = 0
        if typ == "submit":
            score += 3
        if any(h in blob for h in SUBMIT_HINTS):
            score += 5
        if score:
            scored.append((score, f))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    return scored[0][1]


class _FormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.fields: list[FieldHint] = []
        self._label_for: dict[str, str] = {}
        self._cur_label_for = ""
        self._cur_label_text: list[str] = []
        self._in_label = False
        self._in_button = False
        self._btn: FieldHint | None = None
        self._pending_labels: list[tuple[FieldHint, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if tag == "label":
            self._in_label = True
            self._cur_label_for = a.get("for", "")
            self._cur_label_text = []
        if tag in {"input", "textarea", "select"}:
            hint = FieldHint(tag=tag, type=a.get("type", "text" if tag == "input" else tag),
                             name=a.get("name", ""), id=a.get("id", ""),
                             placeholder=a.get("placeholder", ""), value=a.get("value", ""))
            self.fields.append(hint)
            self._pending_labels.append((hint, a.get("id", "")))
        if tag == "button":
            self._in_button = True
            self._btn = FieldHint(tag="button", type=a.get("type", "submit"),
                                  name=a.get("name", ""), id=a.get("id", ""),
                                  value=a.get("value", ""))
        if tag == "input" and a.get("type", "").lower() in {"submit", "button", "image"}:
            self.fields.append(FieldHint(tag="input", type=a.get("type", ""),
                                         name=a.get("name", ""), id=a.get("id", ""),
                                         value=a.get("value", ""), text=a.get("value", "")))

    def handle_endtag(self, tag: str) -> None:
        if tag == "label" and self._in_label:
            text = "".join(self._cur_label_text).strip()
            if self._cur_label_for:
                self._label_for[self._cur_label_for] = text
            self._in_label = False
        if tag == "button" and self._btn is not None:
            self.fields.append(self._btn)
            self._btn = None
            self._in_button = False

    def handle_data(self, data: str) -> None:
        if self._in_label:
            self._cur_label_text.append(data)
        if self._in_button and self._btn is not None:
            self._btn.text += data

    def finish(self) -> list[FieldHint]:
        for hint, fid in self._pending_labels:
            if fid and fid in self._label_for:
                hint.label = self._label_for[fid]
        return self.fields


def parse_form_fields(html: str) -> list[FieldHint]:
    p = _FormParser()
    try:
        p.feed(html or "")
        p.close()
    except Exception:  # noqa: BLE001 — 壞掉的 HTML 仍盡量用已讀到的欄位
        pass
    return p.finish()


def redact(text: str, settings: GaslineSettings) -> str:
    """把帳密從要存檔或要顯示的文字裡拿掉。"""
    out = text or ""
    if settings.password:
        out = out.replace(settings.password, "***")
    if settings.email:
        out = out.replace(settings.email, settings.email_masked)
    return out


def latest_confirmed_int(data_dir: Path) -> int | None:
    from .storage import last_ok_record
    rec = last_ok_record(data_dir)
    if rec is None or rec.reading is None:
        return None
    return int(rec.reading)


def find_report_photo(data_dir: Path, reading: int | None = None) -> Path | None:
    """找出要上傳的瓦斯表照片。優先用這筆讀數留下的圖，否則用最新截圖。"""
    from .storage import last_ok_record

    rec = last_ok_record(data_dir)
    candidates: list[Path] = []
    if rec is not None and (reading is None or rec.reading == reading) and rec.image:
        candidates.append(Path(rec.image))
        candidates.append(data_dir / Path(rec.image).name)
    candidates.extend([
        data_dir / "latest.jpg",
        data_dir / "latest_full.jpg",
    ])
    for path in candidates:
        if path.is_file() and path.stat().st_size > 0:
            return path
    return None


def required_field_errors(*, tel: str, addr: str, a2: str, a3: str, a4: str,
                          gasnumber: str) -> list[str]:
    """對照網站 submitAction()：缺欄就不要送。"""
    errors = []
    if not str(tel or "").strip():
        errors.append("電話是空的")
    if str(a2 or "") in {"", "0"}:
        errors.append("縣市還沒選")
    if str(a3 or "") in {"", "0"}:
        errors.append("行政區還沒選")
    if str(a4 or "") in {"", "0"}:
        errors.append("路名還沒選")
    if not str(addr or "").strip():
        errors.append("地址是空的")
    text = str(gasnumber or "").strip()
    if not text or not text.isdigit():
        errors.append("瓦斯表度數不是數字")
    return errors


def photo_attached(data_url: str) -> bool:
    return str(data_url or "").startswith("data:image")


def dump_root(data_dir: Path) -> Path:
    return data_dir / "gasline"


def profile_dir(data_dir: Path) -> Path:
    return dump_root(data_dir) / "profile"


def is_running() -> bool:
    return _running


def _new_dump_dir(data_dir: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = dump_root(data_dir) / stamp
    path.mkdir(parents=True, exist_ok=True)
    return path


def _save_dump(page, folder: Path, step: str, settings: GaslineSettings) -> None:
    try:
        page.screenshot(path=str(folder / f"{step}.png"), full_page=True)
    except Exception:  # noqa: BLE001
        log.warning("瓦斯回報：截圖失敗（%s）", step)
    try:
        html = redact(page.content(), settings)
        (folder / f"{step}.html").write_text(html, encoding="utf-8")
    except Exception:  # noqa: BLE001
        log.warning("瓦斯回報：存 HTML 失敗（%s）", step)


def _page_text(page) -> str:
    try:
        return page.inner_text("body")
    except Exception:  # noqa: BLE001
        try:
            return page.content()
        except Exception:  # noqa: BLE001
            return ""


def _on_line_login(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return "access.line.me" in host or "line.me" in host


def _click_first(page, selectors: list[str], timeout: int = 2500) -> bool:
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            if loc.count() == 0:
                continue
            loc.click(timeout=timeout)
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _fill_line_login(page, settings: GaslineSettings) -> None:
    """LINE 登入頁預設常是 QR，先切到電子郵件登入再填 tid / tpasswd。"""
    email_switch = [
        "text=電子郵件帳號登入",
        "text=以電子郵件登入",
        "text=Email address login",
        "text=Log in with email",
        "a.MdBtn02",
        "button:has-text('電子郵件')",
        "a:has-text('電子郵件')",
        "button:has-text('Email')",
        "a:has-text('Email')",
    ]
    tid = page.locator("input[name='tid']")
    if tid.count() == 0:
        _click_first(page, email_switch, timeout=4000)
        page.wait_for_timeout(800)
    try:
        page.wait_for_selector("input[name='tid']", timeout=LOGIN_TIMEOUT_MS)
    except Exception as e:
        raise GaslineError("LINE 登入頁找不到電子郵件欄（input[name=tid]）") from e
    page.fill("input[name='tid']", settings.email)
    page.fill("input[name='tpasswd']", settings.password)
    clicked = _click_first(page, [
        "button:has-text('登入')",
        "button:has-text('Log in')",
        "button:has-text('Login')",
        "button[type='submit']",
        "input[type='submit']",
    ], timeout=4000)
    if not clicked:
        page.locator("input[name='tpasswd']").press("Enter")


def _maybe_consent(page) -> None:
    _click_first(page, [
        "button:has-text('許可')",
        "button:has-text('同意')",
        "button:has-text('Allow')",
        "button:has-text('Continue')",
        "button:has-text('繼續')",
        "input[type='submit'][value*='許可']",
        "input[type='submit'][value*='Allow']",
    ], timeout=2500)


def _verify_code_from_page(page) -> str:
    for sel in (".mdMN06Number", ".MdMN06DigitCode", "[class*='DigitCode']",
                "[class*='pincode']", "[class*='PinCode']", "p.mdMN06Number"):
        loc = page.locator(sel).first
        try:
            if loc.count():
                code = extract_verify_code(loc.inner_text())
                if code:
                    return code
        except Exception:  # noqa: BLE001
            continue
    return extract_verify_code(_page_text(page))


def _wait_line_verification(page, settings: GaslineSettings, dump: Path,
                            on_verify) -> str:
    """若出現 LINE 裝置驗證，通知呼叫端並等到過關或逾時。回傳驗證碼（沒有就空字串）。"""
    text = _page_text(page)
    kind = classify_page(text, page.url)
    if kind != "verify" and "pincode" not in page.url.lower() and "pincode" not in text.lower():
        # 再看有沒有驗證碼區塊
        if page.locator(".mdMN06Number, .MdMN06DigitCode").count() == 0:
            return ""
    code = _verify_code_from_page(page)
    _save_dump(page, dump, "03-line-verify", settings)
    if on_verify:
        on_verify(code)
    deadline = time.time() + settings.verify_wait_sec
    while time.time() < deadline:
        page.wait_for_timeout(2000)
        if not _on_line_login(page.url):
            return code
        kind = classify_page(_page_text(page), page.url)
        if kind == "login_failed":
            raise GaslineError("LINE 登入失敗")
        if kind != "verify" and page.locator("input[name='tid']").count():
            raise GaslineError("LINE 驗證沒完成，又回到登入頁")
    raise GaslineError(f"LINE 裝置驗證逾時（等了 {settings.verify_wait_sec} 秒"
                       + (f"，驗證碼 {code}" if code else "") + "）")


def _ensure_logged_in(page, settings: GaslineSettings, dump: Path, on_verify) -> str:
    page.goto(settings.url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
    page.wait_for_timeout(1200)
    _save_dump(page, dump, "01-open", settings)
    verify_code = ""
    # 可能連續經過 LINE 登入、驗證、授權
    for _ in range(8):
        url = page.url
        text = _page_text(page)
        kind = classify_page(text, url)
        if kind == "not_open":
            return verify_code
        if not _on_line_login(url) and "login" not in urlparse(url).path.lower():
            _maybe_consent(page)
            return verify_code
        if page.locator("input[name='tid']").count() or page.locator("input[name='tpasswd']").count() \
                or "qr" in url.lower() or classify_page(text, url) == "login":
            if page.locator("input[name='tid']").count() == 0:
                _save_dump(page, dump, "02-line-qr", settings)
            _fill_line_login(page, settings)
            page.wait_for_timeout(1500)
            _save_dump(page, dump, "02-line-login", settings)
            kind = classify_page(_page_text(page), page.url)
            if kind == "login_failed":
                raise GaslineError("LINE 帳號或密碼不正確")
        verify_code = _wait_line_verification(page, settings, dump, on_verify) or verify_code
        _maybe_consent(page)
        page.wait_for_timeout(800)
        if not _on_line_login(page.url):
            _save_dump(page, dump, "04-after-login", settings)
            return verify_code
    if _on_line_login(page.url):
        raise GaslineError("LINE 登入沒完成")
    return verify_code


def _input_value(page, selector: str) -> str:
    loc = page.locator(selector)
    try:
        if loc.count() == 0:
            return ""
        return loc.first.input_value()
    except Exception:  # noqa: BLE001
        try:
            return loc.first.get_attribute("value") or ""
        except Exception:  # noqa: BLE001
            return ""


def _fill_gasnumber(page, reading: int) -> None:
    if page.locator("#gasnumber").count():
        page.fill("#gasnumber", str(reading))
        return
    reading_field = pick_reading_field(parse_form_fields(page.content())) or _playwright_reading_field(page)
    if reading_field is None:
        raise GaslineError("找不到度數欄。請看 data/gasline/ 裡這次的截圖和 HTML，再改選擇規則")
    page.fill(_field_selector(reading_field), str(reading))


def _upload_meter_photo(page, photo: Path, dump: Path, settings: GaslineSettings) -> int:
    """把照片塞進 #file5，等到網站把 data URL 寫進 #H_inguid。回傳 data URL 長度。"""
    if not photo.is_file():
        raise GaslineError("照片上傳失敗：找不到瓦斯表截圖")
    file_input = page.locator("#file5")
    if file_input.count() == 0:
        file_input = page.locator("input[type='file']")
    if file_input.count() == 0:
        raise GaslineError("照片上傳失敗：頁面上沒有照片欄")
    try:
        file_input.first.set_input_files(str(photo))
        page.wait_for_function(
            """() => {
                const el = document.querySelector('#H_inguid');
                return !!(el && (el.value || '').startsWith('data:image'));
            }""",
            timeout=PHOTO_WAIT_MS,
        )
    except GaslineError:
        raise
    except Exception as e:
        raise GaslineError("照片上傳失敗") from e
    data_url = _input_value(page, "#H_inguid")
    if not photo_attached(data_url):
        raise GaslineError("照片上傳失敗")
    _save_dump(page, dump, "06b-photo", settings)
    return len(data_url)


def _assert_form_ready(page, reading: int) -> None:
    errors = required_field_errors(
        tel=_input_value(page, "#tel") or _input_value(page, "input[name='tel']"),
        addr=_input_value(page, "#addr") or _input_value(page, "input[name='addr']"),
        a2=_input_value(page, "#a2") or _input_value(page, "select[name='a2']"),
        a3=_input_value(page, "#a3") or _input_value(page, "select[name='a3']"),
        a4=_input_value(page, "#a4") or _input_value(page, "select[name='a4']"),
        gasnumber=_input_value(page, "#gasnumber") or str(reading),
    )
    if errors:
        raise GaslineError("表單欄位不完整：" + "、".join(errors))


def _swal_text(page) -> str:
    parts = []
    for sel in (".swal-title", ".swal-text", ".swal-modal"):
        loc = page.locator(sel)
        try:
            if loc.count():
                text = loc.first.inner_text().strip()
                if text:
                    parts.append(text)
        except Exception:  # noqa: BLE001
            continue
    return " ".join(parts)


def _wait_submit_result(page) -> None:
    try:
        page.wait_for_selector(".swal-overlay--show-modal, .swal-modal", timeout=8000)
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        page.wait_for_load_state("domcontentloaded", timeout=NAV_TIMEOUT_MS)
    except Exception:  # noqa: BLE001
        pass
    page.wait_for_timeout(1500)


def _fill_and_maybe_submit(page, reading: int, dry_run: bool, dump: Path,
                           settings: GaslineSettings, photo: Path | None) -> tuple[str, str, int]:
    """填度數、上傳照片。dry_run 不按送出。回傳 (outcome, confirmation, photo_data_url_len)。"""
    _save_dump(page, dump, "05-form", settings)
    text = _page_text(page)
    kind = classify_page(text, page.url)
    if kind == "not_open":
        return "not_open", text.strip()[:300], 0
    if kind == "already":
        return "already", text.strip()[:300], 0
    _fill_gasnumber(page, reading)
    if photo is None:
        raise GaslineError("照片上傳失敗：找不到瓦斯表截圖")
    photo_len = _upload_meter_photo(page, photo, dump, settings)
    _assert_form_ready(page, reading)
    _save_dump(page, dump, "06-filled", settings)
    if dry_run:
        return "dry_run", f"已填入 {reading}，照片已附上（data URL {photo_len} 字），試跑沒有送出", photo_len
    clicked = False
    if page.locator("#supplier_add").count():
        try:
            page.locator("#supplier_add").click(timeout=4000)
            clicked = True
        except Exception:  # noqa: BLE001
            clicked = False
    if not clicked:
        submit = pick_submit_control(parse_form_fields(page.content()))
        if submit is not None:
            try:
                page.locator(_field_selector(submit)).first.click(timeout=4000)
                clicked = True
            except Exception:  # noqa: BLE001
                clicked = False
    if not clicked:
        clicked = _click_first(page, [
            "input[value*='確定送出']", "button:has-text('送出')", "input[type='submit']",
        ], timeout=4000)
    if not clicked:
        raise GaslineError("找不到送出按鈕。請看 data/gasline/ 裡這次的截圖和 HTML")
    _wait_submit_result(page)
    _save_dump(page, dump, "07-after-submit", settings)
    swal = _swal_text(page)
    after = _page_text(page)
    blob = " ".join(x for x in (swal, after) if x)
    kind = classify_page(blob, page.url)
    snippet = " ".join(blob.split())[:300]
    if page.locator(".swal-icon--error").count():
        return "failed", snippet or "網站跳出錯誤", photo_len
    if page.locator(".swal-icon--success").count():
        return "success", snippet or "網站顯示成功", photo_len
    if kind == "not_open":
        return "not_open", snippet, photo_len
    if kind in {"success", "already"}:
        return "success" if kind == "success" else "already", snippet, photo_len
    if kind == "failed" or "錯誤" in blob or "失敗" in blob:
        return "failed", snippet, photo_len
    if page.locator("#gasnumber").count() == 0 and page.locator("#supplier_add").count() == 0:
        return "success", snippet or "已送出（頁面沒有寫明成功字樣）", photo_len
    return "unknown", snippet, photo_len


def _field_selector(field: FieldHint) -> str:
    if field.id:
        return f"#{_css_escape(field.id)}"
    if field.name:
        return f"{field.tag}[name='{field.name}']"
    if field.tag == "button" and field.text.strip():
        return f"button:has-text('{field.text.strip()[:20]}')"
    if field.value:
        return f"{field.tag}[value='{field.value}']"
    return field.tag


def _css_escape(value: str) -> str:
    return re.sub(r"([^a-zA-Z0-9_-])", r"\\\1", value)


def _playwright_reading_field(page) -> FieldHint | None:
    hints: list[FieldHint] = []
    loc = page.locator("input, textarea")
    try:
        n = loc.count()
    except Exception:  # noqa: BLE001
        return None
    for i in range(min(n, 30)):
        el = loc.nth(i)
        try:
            if not el.is_visible():
                continue
            hints.append(FieldHint(
                tag="input",
                type=el.get_attribute("type") or "text",
                name=el.get_attribute("name") or "",
                id=el.get_attribute("id") or "",
                placeholder=el.get_attribute("placeholder") or "",
            ))
        except Exception:  # noqa: BLE001
            continue
    return pick_reading_field(hints)


def _launch_context(playwright, data_dir: Path):
    profile = profile_dir(data_dir)
    profile.mkdir(parents=True, exist_ok=True)
    return playwright.chromium.launch_persistent_context(
        user_data_dir=str(profile),
        headless=True,
        locale="zh-TW",
        viewport={"width": 1280, "height": 900},
        user_agent=("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
        ignore_https_errors=False,
    )


def run_browser_report(cfg, reading: int, *, dry_run: bool,
                       on_verify=None) -> ReportResult:
    """開瀏覽器走完整條路。呼叫端負責鎖和 Discord。"""
    settings = load_settings()
    dump = _new_dump_dir(cfg.data_dir)
    photo = find_report_photo(cfg.data_dir, reading)
    photo_path = str(photo) if photo else ""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return ReportResult(ok=False, outcome="failed", reading=reading, dry_run=dry_run,
                            message="沒有安裝 Playwright。請重建 Docker 映像檔。",
                            dump_dir=str(dump), error="no_playwright", photo_path=photo_path)
    photo_len = 0
    try:
        with sync_playwright() as p:
            context = _launch_context(p, cfg.data_dir)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.set_default_timeout(NAV_TIMEOUT_MS)
                verify = _ensure_logged_in(page, settings, dump, on_verify)
                text = _page_text(page)
                kind = classify_page(text, page.url)
                if kind == "not_open":
                    return ReportResult(ok=False, outcome="not_open", reading=reading, dry_run=dry_run,
                                        message="目前不是回報期間", confirmation=text.strip()[:300],
                                        dump_dir=str(dump), verify_code=verify, error="not_open",
                                        photo_path=photo_path)
                outcome, confirmation, photo_len = _fill_and_maybe_submit(
                    page, reading, dry_run, dump, settings, photo)
            finally:
                context.close()
    except GaslineError as e:
        msg = redact(str(e), settings)
        if "照片上傳失敗" in msg:
            outcome = "photo_failed"
        elif "驗證逾時" in msg:
            outcome = "verify_timeout"
        elif "登入" in msg or "密碼" in msg:
            outcome = "login_failed"
        elif "表單欄位不完整" in msg:
            outcome = "form_incomplete"
        else:
            outcome = "failed"
        return ReportResult(ok=False, outcome=outcome, reading=reading, dry_run=dry_run,
                            message=msg, dump_dir=str(dump), error=outcome,
                            photo_path=photo_path, photo_data_url_len=photo_len)
    except Exception as e:  # noqa: BLE001
        log.exception("瓦斯回報瀏覽器流程錯誤")
        return ReportResult(ok=False, outcome="failed", reading=reading, dry_run=dry_run,
                            message=redact(f"瀏覽器流程失敗：{e}", settings),
                            dump_dir=str(dump), error="failed", photo_path=photo_path)

    if outcome == "dry_run":
        return ReportResult(ok=True, outcome="dry_run", reading=reading, dry_run=True,
                            message=confirmation, confirmation=confirmation, dump_dir=str(dump),
                            photo_path=photo_path, photo_data_url_len=photo_len)
    if outcome in {"success", "already"}:
        msg = "網站顯示這一期已經回報過" if outcome == "already" else "已送出"
        return ReportResult(ok=True, outcome="success" if outcome == "success" else "already",
                            reading=reading, dry_run=False, message=msg,
                            confirmation=confirmation, dump_dir=str(dump),
                            photo_path=photo_path, photo_data_url_len=photo_len)
    if outcome == "not_open":
        return ReportResult(ok=False, outcome="not_open", reading=reading, dry_run=dry_run,
                            message="目前不是回報期間", confirmation=confirmation,
                            dump_dir=str(dump), error="not_open",
                            photo_path=photo_path, photo_data_url_len=photo_len)
    return ReportResult(ok=False, outcome=outcome or "failed", reading=reading, dry_run=dry_run,
                        message=confirmation or "送出後看不出成功或失敗",
                        confirmation=confirmation, dump_dir=str(dump), error=outcome or "failed",
                        photo_path=photo_path, photo_data_url_len=photo_len)


def run_report(cfg, reading: int | None = None, *, dry_run: bool = False,
               period: str | None = None, force: bool = False,
               on_verify=None, auto: bool | None = None) -> ReportResult:
    """對外入口：檢查設定、本期是否已送、節流，再跑瀏覽器。"""
    global _last_run_ts, _running
    settings = load_settings()
    if not settings.enabled and not force:
        return ReportResult(ok=False, outcome="disabled", message="自動回報已關閉（config.toml [gasline] enabled=false）",
                            error="disabled", dry_run=dry_run)
    if not settings.url:
        return ReportResult(ok=False, outcome="not_configured",
                            message="還沒設定回報網址（config.toml [gasline] url）",
                            error="not_configured", dry_run=dry_run)
    if not settings.email or not settings.password:
        return ReportResult(ok=False, outcome="not_configured",
                            message="還沒設定 LINE 帳密（.env 的 GASLINE_LINE_EMAIL / GASLINE_LINE_PASSWORD）",
                            error="not_configured", dry_run=dry_run)
    if reading is None:
        reading = latest_confirmed_int(cfg.data_dir)
    if reading is None:
        return ReportResult(ok=False, outcome="no_reading", message="還沒有確認過的成功讀數",
                            error="no_reading", dry_run=dry_run)
    today = date.today()
    period = period if period is not None else period_key(today, settings) or today.strftime("%Y-%m")
    from .storage import gasline_report_done, record_gasline_report
    if not dry_run and not force and gasline_report_done(cfg.data_dir, period):
        return ReportResult(ok=False, outcome="already_submitted", reading=reading,
                            message=f"{period} 這一期已經回報過了，不重複送",
                            error="already_submitted")

    with _run_lock:
        if time.time() - _last_run_ts < MIN_INTERVAL:
            return ReportResult(ok=False, outcome="rate_limited", reading=reading, dry_run=dry_run,
                                message=f"剛剛才跑過，請等 {MIN_INTERVAL} 秒再試",
                                error="rate_limited")
        _running = True
        _last_run_ts = time.time()
        try:
            log.info("瓦斯回報：%s %s m³%s", "試跑" if dry_run else "送出", reading,
                     f"（帳號 {settings.email_masked}）")
            result = run_browser_report(cfg, reading, dry_run=dry_run, on_verify=on_verify)
        finally:
            _running = False

    record_gasline_report(cfg.data_dir, period, reading, result.ok and not dry_run,
                          result.outcome, result.message, result.confirmation, dry_run=dry_run,
                          auto=auto)
    return result


def discord_webhook() -> str:
    from dotenv import load_dotenv
    from .config import PROJECT_DIR
    load_dotenv(PROJECT_DIR / ".env")
    return os.environ.get("DISCORD_WEBHOOK_URL", "").strip()


def notify_report_result(cfg, result: ReportResult, *, auto: bool, today: date | None = None) -> None:
    """把回報結果發到 Discord。試跑不發。自動失敗／期間未開一天一則；手動每次都發。"""
    if result.dry_run or result.error == "already_submitted":
        return
    today = today or date.today()
    webhook = discord_webhook()
    photo = Path(result.photo_path) if result.photo_path else None
    text = discord_result_text(result, today, auto)
    if not auto:
        notify_discord(webhook, text, photo)
        return
    from .storage import add_notice, notice_sent
    if result.ok:
        notify_discord(webhook, text, photo)
        return
    key = (f"gasline-not-open-{today.isoformat()}" if result.outcome == "not_open"
           else f"gasline-fail-{today.isoformat()}")
    if notice_sent(cfg.data_dir, key):
        return
    add_notice(cfg.data_dir, key, "sent", result.message)
    notify_discord(webhook, text, photo)


def submit_and_notify(cfg, reading: int | None = None, *, dry_run: bool = False,
                      period: str | None = None, force: bool = False,
                      auto: bool = False) -> ReportResult:
    """跑一次回報。真的送出（含手動）會發 Discord；試跑不發。"""
    settings = load_settings()
    webhook = discord_webhook()

    def on_verify(code: str) -> None:
        if dry_run:
            return
        notify_discord(webhook, discord_verify_text(code, settings.verify_wait_sec))

    result = run_report(cfg, reading, dry_run=dry_run, period=period, force=force,
                        on_verify=None if dry_run else on_verify, auto=auto)
    notify_report_result(cfg, result, auto=auto)
    if result.ok and not result.dry_run:
        log.info("瓦斯回報：已送出 %s m³（%s）", result.reading, "自動" if auto else "手動")
    elif not result.dry_run and result.error != "already_submitted":
        log.warning("瓦斯回報失敗：%s", result.message)
    return result


def notify_discord(webhook: str, content: str, image: Path | None = None) -> None:
    if not webhook:
        log.warning("%s（沒有 Discord，不發）", content.replace("\n", " "))
        return
    from .weekly import send_discord
    err = send_discord(webhook, content, image)
    if err:
        log.error("瓦斯回報 Discord 發送失敗：%s", err)


def discord_verify_text(code: str, wait_sec: int) -> str:
    shown = code or "（畫面沒讀到數字，請看儀表板或 data/gasline/ 截圖）"
    mins = max(1, wait_sec // 60)
    return (f"🔐 **LINE 登入需要在手機上確認**\n"
            f"驗證碼：**{shown}**\n"
            f"請打開 LINE App 確認這個數字。我會等大約 {mins} 分鐘。")


def discord_result_text(result: ReportResult, today: date, auto: bool) -> str:
    head = f"📤 **{'自動' if auto else '手動'}回報瓦斯度數** {today:%m/%d}"
    reading = f"{result.reading} m³" if result.reading is not None else "—"
    if result.outcome == "not_open":
        extra = f"\n網站說：{result.confirmation}" if result.confirmation else ""
        return f"{head}\n⏳ **目前不是回報期間**，度數 {reading} 沒有送出。{extra}"
    if result.ok:
        extra = f"\n網站回覆：{result.confirmation}" if result.confirmation else ""
        return f"{head}\n✅ 已送出 **{reading}**。{extra}"
    retry = "若是暫時失敗，今天稍後還會再試，這則提醒今天不會重複。" if auto else "可以再按一次「立即回報瓦斯度數」，或自己打開抄表網頁填寫。"
    return (f"{head}\n❌ **回報失敗**：{result.message}\n"
            f"度數 {reading}。請看儀表板或自己打開抄表網頁填寫。{retry}")
