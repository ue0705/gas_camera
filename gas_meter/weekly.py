"""Discord 週報：每週一中午排程讀完後，把今天和前 7 天的用量整理成一則訊息發到 Discord。

- 中午那次（含重試）成功：整理這 8 天每天中午的度數、這週用量、平均、估計瓦斯費，附上截圖
- 中午那次失敗：一樣發週報，用目前有的資料（有幾天算幾天），開頭提醒「今天中午讀取失敗」
- 待確認的讀數不算成功（不列入用量），會在提醒裡寫讀到多少、為什麼待確認
- 同一週只發一次（notices 表）；Bot 在中午後才啟動、補讀的那次也會發
- Discord Webhook 網址是機密，放在 .env 的 DISCORD_WEBHOOK_URL；沒設就不發

設定在 config.toml 的 [weekly]。手動預覽 / 補發：`python -m gas_meter weekly [--send]`。
"""

import json
import logging
import os
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import Config, load_section
from .reading import Outcome
from .storage import Record, add_notice, all_records, notice_sent

log = logging.getLogger("gas_bot")
WEEKDAYS = "一二三四五六日"
USERNAME = "瓦斯小幫手"
MAX_LEN = 2000          # Discord 一則訊息的字數上限
MAX_DIFF_GAP_DAYS = 7   # 每日表的用量：和前一筆讀數差太多天就不算


@dataclass(frozen=True)
class WeeklySettings:
    enabled: bool = True
    weekday: int = 1        # 1 = 週一 … 7 = 週日
    days: int = 7           # 往前看幾天（今天 + 前 7 天）
    send_image: bool = True
    webhook: str = ""

    @property
    def weekday_name(self) -> str:
        return "週" + WEEKDAYS[self.weekday - 1]


def load_weekly_settings() -> WeeklySettings:
    s = load_section("weekly")
    weekday = int(s.get("weekday", 1))
    if not 1 <= weekday <= 7:
        raise SystemExit("config.toml [weekly] weekday 要是 1～7（1 = 週一）")
    return WeeklySettings(
        enabled=bool(s.get("enabled", True)),
        weekday=weekday,
        days=max(1, int(s.get("days", 7))),
        send_image=bool(s.get("send_image", True)),
        webhook=os.environ.get("DISCORD_WEBHOOK_URL", "").strip(),
    )


def _day(d: date) -> str:
    return f"{d:%m/%d}（{WEEKDAYS[d.weekday()]}）"


def _hm(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%m/%d %H:%M")


def today_schedule_ok(records: list[Record], today: date) -> Record | None:
    return next((r for r in reversed(records) if r.status == "ok" and r.source == "schedule"
                 and r.time[:10] == today.isoformat()), None)


def failure_text(out: Outcome | None, records: list[Record], today: date) -> str:
    """今天中午排程沒成功的原因；成功就回傳空字串。"""
    if out is not None and out.ok:
        return ""
    if out is None:
        return "" if today_schedule_ok(records, today) else "今天中午沒有讀到度數（排程沒有執行或沒有紀錄）"
    retries = int(load_section("schedule").get("retry_count", 6))
    problem = (out.problem or "").strip().splitlines()
    reason = problem[-1] if problem else ""
    if out.status == "pending":
        return f"讀到 {out.display} m³，但{reason or '和之前的讀數接不上'}，標成待確認（沒算進這週用量）"
    what = {
        "capture_failed": "截圖失敗（攝影機連不上或逾時）",
        "unknown_digit": f"有數字認不出來（畫面 {out.text}）" if out.text else "有數字認不出來",
        "rejected": "讀到的度數不合理",
    }.get(out.status, out.status)
    detail = f"：{reason}" if reason and out.status != "capture_failed" else ""
    return f"中午排程試了 {retries + 1} 次都沒成功，{what}{detail}"


# 報告種類：(標題, 這段期間, 上一段期間)
KINDS = {"weekly": ("週報", "這週", "上週"), "monthly": ("月報", "這 30 天", "前 30 天")}
MONTHLY_DAYS = 30


def build_message(records: list[Record], today: date, failure: str = "", days: int = 7,
                  price: float | None = None, kind: str = "weekly", manual: bool = False) -> str:
    """週報 / 月報內容（Discord markdown）。records 是全部紀錄，只取 ok 的。
    manual = 儀表板按鈕手動發的（只用資料庫，不截圖、不提醒中午失敗）。"""
    from .billing import load_billing, period_estimate
    from .dashboard import daily_points

    points = daily_points(records)
    start = today - timedelta(days=days)
    week = [p for p in points if start <= p.day <= today]
    title, this_name, prev_name = KINDS[kind]
    lines = [f"📊 **瓦斯{title}** {_day(start)} ～ {_day(today)}"]
    if manual:
        lines.append("（手動發送：從資料庫整理，沒有另外截圖）")
    if failure:
        lines.append(f"⚠️ **本次截取資料失敗**：{failure}。以下用目前有的資料整理。")
    lines.append("")

    def rate(ps) -> float | None:
        span = (ps[-1].day - ps[0].day).days if len(ps) >= 2 else 0
        return (ps[-1].reading - ps[0].reading) / span if span > 0 else None

    if len(week) >= 2:
        used = round(week[-1].reading - week[0].reading, 2)
        span = (week[-1].day - week[0].day).days
        cost = f"，約 {round(used * price)} 元" if price else ""
        lines.append(f"{this_name}用了 **{used:.2f} m³**{cost}（{span} 天，平均每天 {used / span:.2f} m³）")
        if week[0].day != start or week[-1].day != today:
            lines.append(f"只有 {_day(week[0].day)}～{_day(week[-1].day)} 的資料")
    elif len(week) == 1:
        lines.append(f"{this_name}只有 1 天有資料（{_day(week[0].day)} {week[0].display} m³），算不出用量")
    else:
        lines.append(f"{this_name}沒有任何成功的讀數")
    lines.append(f"有資料的天數：{len(week)} / {days + 1} 天")

    prev = [p for p in points if start - timedelta(days=days) <= p.day <= start]
    this_rate, prev_rate = rate(week), rate(prev)
    if this_rate is not None and prev_rate:
        diff = (this_rate - prev_rate) / prev_rate * 100
        trend = "持平" if abs(diff) < 5 else (f"多 {diff:.0f}%" if diff > 0 else f"少 {-diff:.0f}%")
        lines.append(f"{prev_name}平均每天 {prev_rate:.2f} m³，{this_name}{trend}")

    if week:
        table = ["日期         中午度數    用量"]
        by_day = {p.day: p for p in week}
        empty: list[date] = []

        def flush() -> None:  # 連續 3 天以上沒資料就併成一行
            if len(empty) >= 3:
                table.append(f"{empty[0]:%m/%d}～{empty[-1]:%m/%d}  —（{len(empty)} 天沒有資料）")
            else:
                table.extend(f"{_day(d)}  —" for d in empty)
            empty.clear()

        for i in range(days + 1):
            d = start + timedelta(days=i)
            p = by_day.get(d)
            if p is None:
                empty.append(d)
                continue
            flush()
            idx = points.index(p)
            diff = ""
            if idx > 0 and (gap := (p.day - points[idx - 1].day).days) <= MAX_DIFF_GAP_DAYS:
                diff = f"{p.reading - points[idx - 1].reading:+.2f}" + (f"（{gap} 天）" if gap > 1 else "")
            table.append(f"{_day(d)}  {p.display:<10}  {diff}".rstrip())
        flush()
        lines += ["```", *table, "```"]

    ok = [r for r in records if r.status == "ok" and r.number is not None]
    if ok:
        latest = ok[-1]
        label = "最後一次成功" if failure else "最新讀數"
        lines.append(f"{label}：{latest.display} m³（{_hm(latest.time)}）")
        b = load_billing()
        est = period_estimate(points, latest.number, latest.time, b, today) if b else None
        if est:
            s, e = date.fromisoformat(est["start"]), date.fromisoformat(est["end"])
            since = f"，從 {date.fromisoformat(est['base_day']):%m/%d} 起算" if est["partial"] else ""
            text = (f"本期（{s:%m/%d}～{e:%m/%d}）到目前 {est['used']:.2f} m³，"
                    f"約 {est['cost_so_far']} 元（含基本費{since}）")
            if est["projected_cost"] is not None:
                text += f"；照這個速度整期約 {est['projected_cost']} 元"
            lines.append(text)

    msg = "\n".join(lines)
    return msg if len(msg) <= MAX_LEN else msg[:MAX_LEN - 1] + "…"


def send_discord(webhook: str, content: str, image: Path | None = None, timeout: float = 20) -> str | None:
    """發到 Discord Webhook；成功回傳 None，失敗回傳原因（不含網址，網址是機密）。"""
    payload = {"content": content, "username": USERNAME, "allowed_mentions": {"parse": []}}
    if image is not None and image.exists():
        boundary = uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
                f"Content-Type: application/json\r\n\r\n{json.dumps(payload, ensure_ascii=False)}\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"meter.jpg\"\r\n"
                f"Content-Type: image/jpeg\r\n\r\n").encode() + image.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        ctype = f"multipart/form-data; boundary={boundary}"
    else:
        body = json.dumps(payload, ensure_ascii=False).encode()
        ctype = "application/json"
    for attempt in range(2):
        req = urllib.request.Request(webhook, data=body, method="POST",
                                     headers={"Content-Type": ctype, "User-Agent": "gas-meter (webhook)"})
        try:
            with urllib.request.urlopen(req, timeout=timeout):
                return None
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt == 0:  # 被限流：照 Discord 說的秒數等一下再試一次
                try:
                    wait = float(json.loads(e.read() or b"{}").get("retry_after", 2))
                except ValueError:
                    wait = 2
                time.sleep(min(wait, 30))
                continue
            return f"Discord 回應 HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            return f"連不上 Discord（{getattr(e, 'reason', e)}）"
    return "Discord 一直限流"


class WeeklyReporter:
    """接在每日排程後面：排程讀完（含重試）、或啟動補讀後呼叫 on_scheduled_reading。"""

    def __init__(self, cfg: Config, ws: WeeklySettings | None = None):
        self.cfg = cfg
        self.ws = ws or load_weekly_settings()

    def describe(self) -> str:
        if not self.ws.enabled:
            return "Discord 週報已關閉"
        if not self.ws.webhook:
            return "Discord 週報：.env 沒有設定 DISCORD_WEBHOOK_URL，不會發"
        return f"Discord 週報：每{self.ws.weekday_name}中午排程讀完後發（今天和前 {self.ws.days} 天）"

    def build(self, out: Outcome | None, today: date) -> tuple[str, Path | None]:
        records = all_records(self.cfg.data_dir)
        failure = failure_text(out, records, today)
        from .billing import load_billing
        b = load_billing()
        content = build_message(records, today, failure, self.ws.days, b.price if b else None)
        image = None
        if self.ws.send_image:
            image = out.image if out is not None and out.image else self.cfg.data_dir / "latest.jpg"
            if failure and (out is None or out.image is None):
                image = None  # 失敗又沒有這次的截圖：不要附上舊的畫面
        return content, image

    def send(self, out: Outcome | None, today: date, key: str) -> str | None:
        if not self.ws.webhook:
            return ".env 沒有設定 DISCORD_WEBHOOK_URL"
        content, image = self.build(out, today)
        err = send_discord(self.ws.webhook, content, image)
        add_notice(self.cfg.data_dir, key, "failed" if err else "sent", err or "")
        if err:
            log.error("Discord 週報發送失敗：%s", err)
        else:
            log.info("📨 Discord 週報已發送（%s）", key)
        return err

    @property
    def ready(self) -> bool:
        return bool(self.ws.webhook)

    def send_db_report(self, kind: str, today: date | None = None) -> str | None:
        """儀表板「在 Discord 中週報 / 月報（純 DB）」：只用資料庫整理，不截圖。成功回傳 None。"""
        if not self.ws.webhook:
            return ".env 沒有設定 DISCORD_WEBHOOK_URL"
        today = today or datetime.now().date()
        from .billing import load_billing
        b = load_billing()
        days = MONTHLY_DAYS if kind == "monthly" else self.ws.days
        content = build_message(all_records(self.cfg.data_dir), today, "", days, b.price if b else None,
                                kind=kind, manual=True)
        err = send_discord(self.ws.webhook, content)
        add_notice(self.cfg.data_dir, f"manual-{kind}-{today.isoformat()}", "failed" if err else "sent", err or "儀表板")
        if err:
            log.error("Discord %s發送失敗：%s", KINDS[kind][0], err)
        else:
            log.info("📨 Discord %s已發送（儀表板，純資料庫）", KINDS[kind][0])
        return err

    def send_reading(self, out: Outcome) -> str | None:
        """儀表板「在 LINE/Discord 中報一次（含立即）」：剛讀到的度數＋截圖發到 Discord。"""
        if not self.ws.webhook:
            return ".env 沒有設定 DISCORD_WEBHOOK_URL"
        content = f"📷 **瓦斯表度數：{out.display} m³**（截圖時間 {out.time:%m/%d %H:%M}，儀表板立即讀取）"
        err = send_discord(self.ws.webhook, content, out.image if self.ws.send_image else None)
        add_notice(self.cfg.data_dir, f"manual-now-{out.time:%Y%m%d%H%M%S}", "failed" if err else "sent", err or "")
        if err:
            log.error("Discord 立即回報發送失敗：%s", err)
        else:
            log.info("📨 Discord 立即回報已發送：%s m³", out.display)
        return err

    def next_run(self, now: datetime, hour: int, minute: int) -> datetime | None:
        """下一次自動週報的時間（週報日 + 每日排程的時間）。"""
        if not self.ws.enabled or not self.ws.webhook:
            return None
        for i in range(8):
            d = now.date() + timedelta(days=i)
            t = datetime(d.year, d.month, d.day, hour, minute)
            if d.isoweekday() == self.ws.weekday and t > now:
                return t
        return None

    def build_report_day(self, out: Outcome | None, today: date) -> tuple[str, Path | None]:
        """雙月抄表日（[report]）中午排程讀完後發到 Discord 的內容：和 LINE 同一段文字，失敗就提醒。"""
        from .line_bot import DEFAULT_MESSAGE, format_reading
        from .storage import report_sent

        records = all_records(self.cfg.data_dir)
        failure = failure_text(out, records, today)
        head = f"📅 **抄表日定期回報** {_day(today)}"
        ok = [r for r in records if r.status == "ok" and r.number is not None]
        if failure:
            lines = [head, f"⚠️ **本次截取資料失敗**：{failure}。",
                     "LINE 這期沒有報，請自己看表回報抄表員。"]
            if ok:
                lines.append(f"最後一次成功：{ok[-1].display} m³（{_hm(ok[-1].time)}）")
            image = out.image if out is not None and out.image else None
            return "\n".join(lines), image
        if out is None:  # 今天的排程讀數已經在補讀時記錄了：用那筆
            rec = today_schedule_ok(records, today)
            out = Outcome("ok", datetime.fromisoformat(rec.time), value=rec.reading, decimals=rec.decimals,
                          image=self.cfg.data_dir / "latest.jpg")
        template = str(load_section("report").get("message", DEFAULT_MESSAGE)).strip()
        from .report import load_report_settings
        rs = load_report_settings()
        if report_sent(self.cfg.data_dir, today.strftime("%Y-%m")):
            to_self = any(c.startswith("U") for c in rs.to)
            line = "✅ 已發到你的 LINE 私訊，記得轉傳給抄表員" if to_self else "✅ 已發到 LINE"
        elif not rs.to:
            line = "⚠️ 還沒指定抄表員的 LINE 群組，LINE 沒有發（到儀表板「修改設定」選）"
        else:
            line = "⚠️ LINE 沒有發出去（看執行紀錄）"
        image = out.image if self.ws.send_image and out.image else None
        return "\n".join([head, format_reading(template, out), "", line]), image

    def on_report_day(self, out: Outcome | None) -> None:
        """排程讀完後呼叫：今天是 [report] 的回報日，就把回報也發到 Discord（每期一次）。"""
        try:
            from .report import is_report_day, load_report_settings
            rs = load_report_settings()
            today = datetime.now().date()
            if not rs.enabled or not self.ws.webhook or not is_report_day(today, rs):
                return
            key = f"bimonthly-{today:%Y-%m}"
            if notice_sent(self.cfg.data_dir, key):
                return
            content, image = self.build_report_day(out, today)
            err = send_discord(self.ws.webhook, content, image)
            add_notice(self.cfg.data_dir, key, "failed" if err else "sent", err or "")
            if err:
                log.error("Discord 抄表日回報發送失敗：%s", err)
            else:
                log.info("📨 Discord 抄表日回報已發送（%s）", key)
        except Exception:  # noqa: BLE001 — 不能影響每日排程
            log.exception("Discord 抄表日回報發生錯誤")

    def on_scheduled_reading(self, out: Outcome | None) -> None:
        try:
            self._handle(out)
        except Exception:  # noqa: BLE001 — 不能讓週報的錯誤影響每日排程
            log.exception("Discord 週報發生錯誤")

    def _handle(self, out: Outcome | None) -> None:
        today = datetime.now().date()
        if not self.ws.enabled or not self.ws.webhook or today.isoweekday() != self.ws.weekday:
            return
        key = f"weekly-{today.isoformat()}"
        if notice_sent(self.cfg.data_dir, key):
            return
        self.send(out, today, key)
