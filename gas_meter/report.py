"""定期回報：在指定月份的指定日期（預設雙月 24 日），把當天中午排程讀到的度數主動發到 LINE 群組。

- 不另外截圖，直接用每日排程（[schedule]，預設 12:00）那次的結果
- 那次讀取失敗（例如截圖逾時）就不報，也不補報，由人自己處理
- Bot 啟動時補讀的那次不算，只有排程時間到了的那次才會報

設定在 config.toml 的 [report]。要送去哪些群組：
- [report] to 有填聊天室 ID 就只送那些
- 沒填的話，送到 Bot 目前所有的聊天：一對一的好友和所在的群組
  （加好友、被拉進群組、或有人傳訊息給它時會自動記住；被封鎖或踢出群組就不送）
- .env 有設 LINE_ALLOWED_IDS 的話，只送給清單內的群組
"""

import calendar
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .config import load_section
from .line_bot import GasBot, format_reading
from .reading import Outcome
from .storage import active_chats, add_report, report_sent

log = logging.getLogger("gas_bot")


@dataclass
class ReportSettings:
    enabled: bool
    months: list[int]
    day: int
    to: list[str]


def load_report_settings() -> ReportSettings:
    s = load_section("report")
    months = sorted({int(x) for x in s.get("months", [2, 4, 6, 8, 10, 12])})
    if not months or any(not 1 <= x <= 12 for x in months):
        raise SystemExit("config.toml [report] months 要是 1～12 的月份")
    return ReportSettings(
        enabled=bool(s.get("enabled", True)),
        months=months,
        day=int(s.get("day", 24)),
        to=[str(x).strip() for x in s.get("to", []) if str(x).strip()],
    )


def is_report_day(day: date, rs: ReportSettings) -> bool:
    last_day = calendar.monthrange(day.year, day.month)[1]
    return day.month in rs.months and day.day == min(rs.day, last_day)  # 設 31 遇到小月用月底


def next_report(now: datetime, rs: ReportSettings, hour: int, minute: int) -> datetime | None:
    """下一次定期回報的時間（回報日 + 每日排程的時間）。"""
    if not rs.enabled:
        return None
    for i in range(800):
        day = now.date() + timedelta(days=i)
        if is_report_day(day, rs):
            t = datetime(day.year, day.month, day.day, hour, minute)
            if t > now:
                return t
    return None


def describe(rs: ReportSettings) -> str:
    return f"{'、'.join(str(m) for m in rs.months)} 月的 {rs.day} 日"


class Reporter:
    """接在每日排程後面：排程讀完會呼叫 on_scheduled_reading。"""

    def __init__(self, bot: GasBot, rs: ReportSettings | None = None):
        self.bot = bot
        self.cfg = bot.cfg
        self.rs = rs or load_report_settings()

    def reload(self) -> None:
        """儀表板改設定後呼叫：重新讀 [report]，包含回報文字。"""
        self.rs = load_report_settings()
        self.bot.s.message = str(load_section("report").get("message", self.bot.s.message)).strip()
        log.info(self.describe())

    def report_now(self, out: Outcome) -> tuple[int, list[str]]:
        """儀表板的「在 LINE/Discord 中報一次（含立即）」：用這次讀數推播，回傳 (成功群組數, 錯誤)。"""
        targets = self.targets()
        if not targets:
            return 0, ["還不知道要送去哪裡：先傳一句話給瓦斯小幫手，或把它拉進群組"]
        messages = self.bot.build_messages(format_reading(self.bot.s.message, out), out)
        sent, errors = 0, []
        for chat_id in targets:
            err = self.bot.push(chat_id, messages)
            add_report(self.cfg.data_dir, "manual", chat_id, out.number, "failed" if err else "sent", err or "儀表板")
            if err:
                errors.append(err)
                log.error("手動回報送到 %s 失敗：%s", chat_id, err)
            else:
                sent += 1
                log.info("📣 手動回報已送到 %s：%s m³", chat_id, out.display)
        return sent, errors

    def describe(self) -> str:
        if not self.rs.enabled:
            return "定期回報已關閉"
        return f"定期回報：每年 {describe(self.rs)}，中午排程讀完後主動發到 LINE（讀取失敗就不報）"

    def targets(self) -> list[str]:
        chats = self.rs.to or active_chats(self.cfg.data_dir)
        return [c for c in chats if self.bot._allowed(c)]

    def on_scheduled_reading(self, out: Outcome | None) -> None:
        try:
            self._handle(out)
        except Exception:  # noqa: BLE001 — 不能讓回報的錯誤影響每日排程
            log.exception("定期回報時發生錯誤")

    def _handle(self, out: Outcome | None) -> None:
        today = datetime.now().date()
        if not self.rs.enabled or not is_report_day(today, self.rs):
            return
        period = today.strftime("%Y-%m")
        if report_sent(self.cfg.data_dir, period):
            return
        if out is None or not out.ok:
            log.warning("定期回報：今天中午排程沒有確認的度數（%s），這期不報，請自行處理",
                        f"{out.status} {out.problem}".strip() if out else "沒有新的讀數")
            return
        targets = self.targets()
        if not targets:
            log.warning("定期回報：還不知道要送去哪裡，這期沒有報。"
                        "傳一句話給瓦斯小幫手，或把它拉進群組，就會記住")
            return
        messages = self.bot.build_messages(format_reading(self.bot.s.message, out), out)
        for chat_id in targets:
            err = self.bot.push(chat_id, messages)
            add_report(self.cfg.data_dir, period, chat_id, out.number, "failed" if err else "sent", err or "")
            if err:
                log.error("定期回報送到 %s 失敗：%s", chat_id, err)
            else:
                log.info("📅 定期回報已送到 %s：%s m³", chat_id, out.display)
