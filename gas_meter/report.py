"""定期回報：在指定月份的指定日期（預設雙月 24 日），把當天中午排程讀到的度數主動發到 LINE 群組。

- 不另外截圖，直接用每日排程（[schedule]，預設 12:00）那次的結果
- 那次讀取失敗（例如截圖逾時）就不報，也不補報，由人自己處理
- Bot 啟動時補讀的那次不算，只有排程時間到了的那次才會報

設定在 config.toml 的 [report]。送去哪裡（抄表員的群組不能隨便發，所以分開）：
- 定期回報：只送 [report] to 指定的聊天（通常是抄表員的群組，儀表板「修改設定」可以選）。
  沒指定就不發 LINE（Discord 會提醒）
- 儀表板「在 LINE/Discord 中報一次（含立即）」：只送一對一的好友（自己），不送任何群組
- 被封鎖或踢出群組的聊天不送；.env 有設 LINE_ALLOWED_IDS 的話，只送給清單內的
- 抄表員是 LINE 官方帳號時，Bot 沒辦法直接傳給它（LINE 不讓官方帳號互傳）：
  把 to 設成自己（一對一的好友），回報前面會多一則轉傳提示（forward_hint），自己長按轉傳給抄表員。
  提示和回報在同一次推播裡，只算一則
"""

import calendar
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .config import load_section
from .line_bot import GasBot, format_reading
from .reading import Outcome
from .storage import active_chat_kinds, add_report, report_sent

log = logging.getLogger("gas_bot")


@dataclass
class ReportSettings:
    enabled: bool
    months: list[int]
    day: int
    to: list[str]
    forward_hint: bool = True  # 發給一對一的好友時，前面加一則「長按轉傳給抄表員」的提示


FORWARD_HINT = ("👉 今天是抄表日（{day}）。\n"
                "長按下面的回報文字 →「轉傳」，再勾選瓦斯表照片，一起傳給抄表員的官方帳號。")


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
        forward_hint=bool(s.get("forward_hint", True)),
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
        """儀表板的「在 LINE/Discord 中報一次（含立即）」：只推播給一對一的好友，回傳 (成功數, 錯誤)。"""
        targets = self.button_targets()
        if not targets:
            return 0, ["還沒有一對一的好友：先加瓦斯小幫手好友、傳一句話給它"]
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
        where = f"{len(self.targets())} 個指定的聊天" if self.rs.to else "（還沒指定群組，LINE 不會發）"
        return f"定期回報：每年 {describe(self.rs)}，中午排程讀完後主動發到 LINE {where}（讀取失敗就不報）"

    def targets(self) -> list[str]:
        """定期回報的對象：只有 [report] to 指定、而且 Bot 還在裡面的聊天。"""
        active = active_chat_kinds(self.cfg.data_dir)
        return [c for c in self.rs.to if c in active and self.bot._allowed(c)]

    def button_targets(self) -> list[str]:
        """儀表板按鈕的對象：只有一對一的好友（自己），絕不發到群組。"""
        return [c for c, kind in active_chat_kinds(self.cfg.data_dir).items()
                if kind == "user" and self.bot._allowed(c)]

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
            log.warning("定期回報：還沒指定要發到哪個群組（或 Bot 已不在那個群組），這期 LINE 沒有報。"
                        "到儀表板「修改設定」選抄表員的群組")
            return
        messages = self.bot.build_messages(format_reading(self.bot.s.message, out), out)
        kinds = active_chat_kinds(self.cfg.data_dir)
        for chat_id in targets:
            msgs = messages
            if self.rs.forward_hint and kinds.get(chat_id) == "user":  # 發給自己：前面加轉傳提示（同一次推播，只算一則）
                from linebot.v3.messaging import TextMessage
                msgs = [TextMessage(text=FORWARD_HINT.format(day=f"{today:%m/%d}"))] + list(messages)
            err = self.bot.push(chat_id, msgs)
            add_report(self.cfg.data_dir, period, chat_id, out.number, "failed" if err else "sent", err or "")
            if err:
                log.error("定期回報送到 %s 失敗：%s", chat_id, err)
            else:
                log.info("📅 定期回報已送到 %s：%s m³", chat_id, out.display)
